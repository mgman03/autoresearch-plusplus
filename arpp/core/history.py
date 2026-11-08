"""The code history as git commits, so it can be browsed with ordinary git tools or pushed.

Every accepted version is a commit on `main`, tagged with its id (v0, v1, ...); a rollback
is a new commit on `main` with the earlier version's files. Every evaluated candidate is a
commit on refs/candidates/<exp>-r<n> whose parent is the version it was built on. The
repository (.arpp/history.git) is a record written by arpp, not a place to work:

    git --git-dir .arpp/history.git log --oneline main
    git --git-dir .arpp/history.git diff v1 refs/candidates/alice-2opt-r1
    git --git-dir .arpp/history.git push <remote> main --tags

The snapshot directories under .arpp/ stay the source of truth; this is a second view of them.
"""
import os
import subprocess
import tempfile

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
    parents = [resolve("refs/heads/main"), resolve(candidate) if candidate else None]
    commit = commit_tree(tree_dir, "refs/heads/main", f"{version}: {message}", parents, agent)
    git("update-ref", f"refs/tags/{version}", commit)
    return commit


def record_rollback(version, tree_dir, message, agent="arpp"):
    return commit_tree(tree_dir, "refs/heads/main", f"rollback to {version}: {message}",
                       [resolve("refs/heads/main")], agent)


def record_candidate(name, tree_dir, base_version, message, agent="arpp"):
    return commit_tree(tree_dir, f"refs/candidates/{name}", message, [resolve(f"refs/tags/{base_version}")], agent)
