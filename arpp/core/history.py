"""The code history as git commits, so it can be browsed with ordinary git tools or pushed.

Every accepted version is a commit on `main`, tagged with its id (v0, v1, ...); a rollback
is a new commit on `main` with the earlier version's files. Every evaluated candidate is a
commit on refs/candidates/<exp>-r<n> whose parent is the version it was built on. The
repository (.arpp/history.git) is a record written by arpp, not a place to work:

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


def git(*args, tree=None, index=None, agent="arpp"):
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
    if not HISTORY.exists():
        subprocess.run(["git", "init", "--bare", "--quiet", "--initial-branch=main", str(HISTORY)],
                       check=True, capture_output=True)
        (HISTORY / "info" / "exclude").write_text(EXCLUDE)


def resolve(ref):
    """The commit a ref points to, or None."""
    if not HISTORY.exists():
        return None
    p = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                       env={**os.environ, "GIT_DIR": str(HISTORY)}, capture_output=True, text=True)
    return p.stdout.strip() or None


def commit_tree(tree_dir, ref, message, parents=(), agent="arpp"):
    """Commit the files of tree_dir (any directory) and point `ref` at the commit."""
    ensure_repo()
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, "index")
        git("add", "--all", ".", tree=tree_dir, index=index)
        tree = git("write-tree", tree=tree_dir, index=index)
    args = [x for p in parents if p for x in ("-p", p)]
    commit = git("commit-tree", tree, *args, "-m", message, agent=agent)
    git("update-ref", ref, commit)
    return commit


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


def record_candidate(name, tree_dir, base_version, message, agent="arpp"):
    if not resolve(f"refs/tags/{base_version}"):
        sync()
    commit = commit_tree(tree_dir, f"refs/candidates/{name}", message, [resolve(f"refs/tags/{base_version}")], agent)
    publish(f"refs/candidates/{name}")
    return commit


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
        git("push", "--quiet", url, *(f"{r}:{r}" for r in refs))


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
    dest = Path(dest)
    if dest.exists() or not remote():
        return dest if dest.exists() else None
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
