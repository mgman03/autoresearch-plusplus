"""The code history as git commits, so it can be browsed with ordinary git tools or pushed.

This repository is where the code lives. Every accepted version is a merge commit on `main`
(the previous version and the accepted work), tagged with its id (v0, v1, ...); a rollback is a
new commit on `main` with the earlier version's files. Every checked revision of an experiment
is a commit on its branch exp/<id> (also refs/candidates/<id>-r<n>), starting from the version
it was built on. Merges are git's own (git merge-tree). The folders under .arpp/versions and
.arpp/candidates are a cache of these commits, unpacked when needed. Agents work in plain
folders and never run git themselves; arpp commits for them. To look around:

    git --git-dir .arpp/history.git log --oneline main
    git --git-dir .arpp/history.git diff v1 refs/candidates/alice-2opt-r1
    git --git-dir .arpp/history.git push <remote> main --tags

With [git] remote set (any URL git can push to: GitHub, a bare repo over ssh, a local path),
this is also how code moves between machines. Every new candidate and version is pushed there
before the ledger mentions it, and a machine that lacks a snapshot directory fetches the commit
and unpacks it (see workspace.version_dir and candidate_dir). The ledger itself still goes
through `arpp serve`; only code goes through git.
"""
import io
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
from pathlib import Path

from .paths import HISTORY
from .util import Fail

EXCLUDE = "__pycache__/\n*.pyc\n.DS_Store\n"


def mend():
    """Before any git use: a repository whose HEAD or config vanished is made whole again."""
    if HISTORY.exists() and not ((HISTORY / "HEAD").exists() and (HISTORY / "config").exists()):
        ensure_repo()


def git(*args, tree=None, index=None, agent="arpp"):
    mend()
    if any(str(a).startswith("ext::") for a in args):   # the arpp bridge (remote.bridge_url)
        args = ("-c", "protocol.ext.allow=always", *args)
    env = {**os.environ, "GIT_DIR": str(HISTORY), "GIT_AUTHOR_NAME": agent, "GIT_COMMITTER_NAME": agent,
           "GIT_AUTHOR_EMAIL": f"{agent.replace('/', '.')}@arpp.local", "GIT_COMMITTER_EMAIL": "arpp@arpp.local"}
    if tree:
        env["GIT_WORK_TREE"] = str(tree)
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    p = subprocess.run(["git", *args], env=env, capture_output=True, text=True)
    if p.returncode != 0:
        raise Fail(f"git {args[0]} failed: {p.stderr.strip()[-300:]}")
    return p.stdout.strip()


def ensure_repo():
    """The bare repository, made when missing, and mended when its small files are gone (macOS empties
    /tmp of files it thinks unused; git then calls the folder 'not a git repository'). `git init` on an
    existing repository only adds what is missing: objects and branches stay."""
    if not HISTORY.exists() or not (HISTORY / "HEAD").exists() or not (HISTORY / "config").exists():
        subprocess.run(["git", "init", "--bare", "--quiet", "--initial-branch=main", str(HISTORY)],
                       check=True, capture_output=True)
    exclude = HISTORY / "info" / "exclude"
    if not exclude.exists():
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(EXCLUDE)


def resolve(ref):
    """The commit a ref points to, or None."""
    if not HISTORY.exists():
        return None
    mend()
    p = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                       env={**os.environ, "GIT_DIR": str(HISTORY)}, capture_output=True, text=True)
    return p.stdout.strip() or None


_trees = {}


def tree_of(tree_dir):
    """The git tree object of a directory's files. Snapshots never change, so theirs are remembered."""
    from .paths import STATE
    key = Path(tree_dir).resolve()
    if key in _trees:
        return _trees[key]
    ensure_repo()
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, "index")
        git("add", "--all", ".", tree=tree_dir, index=index)
        tree = git("write-tree", tree=tree_dir, index=index)
    if STATE.resolve() in key.parents:
        _trees[key] = tree
    return tree


def commit_tree(tree_dir, ref, message, parents=(), agent="arpp"):
    """Commit the files of tree_dir (any directory) and point `ref` at the commit."""
    args = [x for p in parents if p for x in ("-p", p)]
    commit = git("commit-tree", tree_of(tree_dir), *args, "-m", message, agent=agent)
    git("update-ref", ref, commit)
    return commit


def merge(base_dir, ours_dir, theirs_dir):
    """git's three-way merge of three directories: (merged tree, ours tree, conflicted paths).
    Conflicted files hold <<<<<<< / >>>>>>> markers in the merged tree."""
    mend()
    base, ours, theirs = (git("commit-tree", tree_of(d), "-m", "merge input") for d in (base_dir, ours_dir, theirs_dir))
    env = {**os.environ, "GIT_DIR": str(HISTORY)}
    p = subprocess.run(["git", "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z",
                        f"--merge-base={base}", ours, theirs], env=env, capture_output=True, text=True)
    if p.returncode not in (0, 1):
        raise Fail(f"git merge-tree failed: {p.stderr.strip()[-300:]}")
    out = p.stdout.split("\0")
    conflicted = sorted({x for x in out[1:] if x}) if p.returncode == 1 else []
    return out[0], git("rev-parse", f"{ours}^{{tree}}"), conflicted


def changed_paths(old_tree, new_tree):
    """[(status, path)] between two trees: A, M, D (and T for a type change)."""
    out = git("diff-tree", "-r", "--no-renames", "--name-status", "-z", old_tree, new_tree)
    parts = [x for x in out.split("\0") if x]
    return list(zip(parts[::2], parts[1::2]))


def blob(tree, path):
    mend()
    p = subprocess.run(["git", "cat-file", "blob", f"{tree}:{path}"], env={**os.environ, "GIT_DIR": str(HISTORY)},
                       capture_output=True)
    if p.returncode:
        raise Fail(f"git cat-file {path} failed: {p.stderr.decode(errors='replace')[-200:]}")
    return p.stdout


def record_version(version, tree_dir, message, agent="arpp", candidate=None):
    """A new accepted version on main; `candidate` (its candidate's ref) becomes a second parent."""
    sync(force=True)                        # main may have moved on another machine (another lead)
    parents = [resolve("refs/heads/main"), resolve(candidate) if candidate else None]
    commit = commit_tree(tree_dir, "refs/heads/main", f"{version}: {message}", parents, agent)
    git("update-ref", f"refs/tags/{version}", commit)
    publish("refs/heads/main", f"refs/tags/{version}")
    return commit


def record_rollback(version, tree_dir, message, agent="arpp"):
    sync(force=True)
    commit = commit_tree(tree_dir, "refs/heads/main", f"rollback to {version}: {message}",
                         [resolve("refs/heads/main")], agent)
    publish("refs/heads/main")
    return commit


def record_candidate(name, tree_dir, base_version, message, agent="arpp", exp=None):
    """A checked revision: refs/candidates/<exp>-r<n>, and the head of the experiment's branch
    exp/<exp>, whose history is its revisions (a revision on a newer version also has that
    version as a parent, as a merge would)."""
    sync(force=True)                        # the branch may have moved on another machine (a merge queue re-check)
    base = resolve(f"refs/tags/{base_version}")
    branch = f"refs/heads/exp/{exp}" if exp else None
    prev = resolve(branch) if branch else None
    parents = [prev, base] if prev and not is_ancestor(base, prev) else [prev or base]
    commit = commit_tree(tree_dir, f"refs/candidates/{name}", message, parents, agent)
    publish(f"refs/candidates/{name}")
    if branch:
        git("update-ref", branch, commit)
        publish("+" + branch)               # a view of the revisions: never let it block a check
    return commit


def is_ancestor(a, b):
    mend()
    p = subprocess.run(["git", "merge-base", "--is-ancestor", a, b], env={**os.environ, "GIT_DIR": str(HISTORY)},
                       capture_output=True)
    return p.returncode == 0


# ---------------------------------------------------------------- moving code through a git remote

def remote():
    """The [git] remote URL, or None when everything is on one machine (or a shared directory)."""
    if "ARPP_GIT_REMOTE" in os.environ:
        return os.environ["ARPP_GIT_REMOTE"] or None
    from .config import load_config
    try:
        return load_config()["git"]["remote"].strip() or None
    except Fail:
        return None


def publish(*refs):
    """Push refs to the remote before the ledger points at them, so nobody looks for missing code."""
    url = remote()
    if url:
        git("push", "--quiet", url, *(f"{r}:{r.lstrip('+')}" for r in refs))


def publish_all():
    """Push everything recorded so far (when [git] remote is set after the project started)."""
    if remote() and HISTORY.exists():
        git("push", "--quiet", remote(), "refs/heads/*:refs/heads/*", "refs/tags/*:refs/tags/*",
            "refs/candidates/*:refs/candidates/*")


_synced = []


def sync(force=False):
    """Fetch every version and candidate from the remote (once per command unless forced)."""
    url = remote()
    if not url or (_synced and not force):
        return
    ensure_repo()
    git("fetch", "--quiet", url, "+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*",
        "+refs/candidates/*:refs/candidates/*")
    _synced.append(True)


def materialize(ref, dest):
    """Unpack the commit at `ref` into the snapshot directory `dest` (read-only, like snapshot()).
    Returns dest, or None if the ref exists nowhere."""
    mend()
    dest = Path(dest)
    if dest.exists():
        return dest
    if not resolve(ref):
        sync(force=bool(_synced))
    if not resolve(ref):
        return None
    data = subprocess.run(["git", "archive", "--format=tar", ref], env={**os.environ, "GIT_DIR": str(HISTORY)},
                          capture_output=True, check=True).stdout
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{dest.name}-", dir=dest.parent))
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(tmp, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    for p in tmp.rglob("*"):
        if p.is_file():
            p.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        tmp.rename(dest)                    # atomic: another process may unpack the same one
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
    return dest
