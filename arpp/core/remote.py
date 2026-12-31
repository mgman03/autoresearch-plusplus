"""Agents on other machines: `arpp remote NAME` on the lead's machine, `arpp connect` on the other.

    lead's machine:   arpp remote carol
                      -> arpp connect lead-host:8766 <token> [--git URL]
    other machine:    mkdir proj && cd proj && arpp connect lead-host:8766 <token>

`connect` saves the address and token in .arpp/remote.json, so later commands there need no
exports, then fetches the project and starts the agent (`arpp launch` for one agent).

There is no handshake beyond the token. On every command the server's first reply carries the
commit of the current project files (branch arpp/project: arpp.toml, the checks, their data;
everything but .arpp/ and work/, minus what .gitignore leaves out) and of `main`. If the local
copy is at another commit, it is brought up to date before the command runs: the lead's
machine is the truth, so the agent always works on the newest config and checks. Code moves
through git: [git] remote on the lead's side, or `--git` here (for example the lead's own
.arpp/history.git over ssh, then no other git host is needed).
"""
import contextlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

from . import history
from .paths import ROOT, STATE, TOOL
from .util import Fail

REMOTE = STATE / "remote.json"
PROJECT_MARK = STATE / "project"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def load_env():
    """Take server, token, agent and git URL from .arpp/remote.json (written by connect)."""
    if not REMOTE.exists():
        return
    r = json.loads(REMOTE.read_text())
    for key, env in (("server", "ARPP_SERVER"), ("token", "ARPP_TOKEN"), ("agent", "ARPP_AGENT"),
                     ("git", "ARPP_GIT_REMOTE")):
        if r.get(key):
            os.environ.setdefault(env, r[key])


# ---------------------------------------------------------------- the lead's side

_project = {"sig": None, "commit": None}
_project_lock = threading.Lock()


def _signature():
    """Cheap fingerprint of the project files: paths, sizes and times, so the tree is only
    rebuilt when something changed."""
    items = []
    for d, dirs, files in os.walk(ROOT):
        rel = os.path.relpath(d, ROOT)
        dirs[:] = sorted(x for x in dirs if x not in (".git", "__pycache__")
                         and not (rel == "." and x in (".arpp", "work")))
        for f in sorted(files):
            try:
                st = os.stat(os.path.join(d, f))
            except OSError:
                continue
            items.append(f"{rel}/{f}:{st.st_size}:{st.st_mtime_ns}")
    return hash("\n".join(items))


def project_commit(cfg):
    """The commit of the current project files on arpp/project, made (and pushed) if they changed."""
    sig = (_signature(), tuple(cfg["git"]["exclude"]))
    with _project_lock:
        if sig == _project["sig"]:
            return _project["commit"]
        history.ensure_repo()
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            index = os.path.join(tmp, "index")
            history.git("add", "--all", "--", ".", ":(exclude).arpp", ":(exclude)work",
                        *(f":(exclude,glob)**/{p}" for p in cfg["git"]["exclude"]), tree=ROOT, index=index)
            tree = history.git("write-tree", tree=ROOT, index=index)
        head = history.resolve("refs/heads/arpp/project")
        if not head or history.git("rev-parse", f"{head}^{{tree}}") != tree:
            head = history.git("commit-tree", tree, *(["-p", head] if head else []), "-m", "project files")
            history.git("update-ref", "refs/heads/arpp/project", head)
            history.publish("refs/heads/arpp/project")
        _project.update(sig=sig, commit=head)
        return head


def hello_info(cfg):
    """What a connecting agent learns first: where the code is and which commits are current."""
    try:
        project = project_commit(cfg)
    except Fail:
        project = None
    return {"project": project, "main": history.resolve("refs/heads/main"),
            "git": cfg["git"]["remote"].strip() or None}


# ---------------------------------------------------------------- the other machine

def connected():
    return REMOTE.exists()


def sync(info):
    """Before a command on a connected machine: same project files and versions as the lead."""
    r = json.loads(REMOTE.read_text())
    changed = False
    # the code: --git if given, else the lead's [git] remote, else through the lead's arpp port
    git_url = r.get("git") or info.get("git") or bridge_url(r["server"])
    for key, value in (("agent", info.get("agent")), ("git", git_url)):
        if value and r.get(key) != value:
            r[key] = value
            changed = True
    if changed:
        REMOTE.write_text(json.dumps(r, indent=1))
    if r.get("git"):
        os.environ["ARPP_GIT_REMOTE"] = r["git"]
    if not history.remote():
        raise Fail("this machine has no way to get the code: reconnect with `arpp connect ... --git URL` "
                   "(e.g. the lead's .arpp/history.git over ssh), or set [git] remote on the lead's machine")
    want = info.get("project")
    if info.get("main") and history.resolve("refs/heads/main") != info["main"] or (
            want and not history.resolve(want)):
        history.sync(force=True)
    have = PROJECT_MARK.read_text().strip() if PROJECT_MARK.exists() else None
    if not want or want == have:
        return
    if not history.resolve(want):
        raise Fail(f"the project files ({want[:10]}) are not at {history.remote()}; is it the lead's git remote?")
    old = history.git("rev-parse", f"{have}^{{tree}}") if have and history.resolve(have) else EMPTY_TREE
    out = history.git("diff-tree", "-r", "--no-renames", "--raw", "-z", old, f"{want}^{{tree}}")
    parts = [x for x in out.split("\0") if x]
    n = 0
    for meta, rel in zip(parts[::2], parts[1::2]):
        mode, status = meta.split()[1], meta.split()[4]
        dest = ROOT / rel
        if status == "D":
            dest.unlink(missing_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                dest.chmod(0o644)
            dest.write_bytes(history.blob(want, rel))
            dest.chmod(0o755 if mode == "100755" else 0o644)
        n += 1
    PROJECT_MARK.write_text(want)
    if not have and not is_person(r.get("agent") or info.get("agent")):   # the lead sees the agent arrive
        from .ledger import append
        append("connected", r.get("agent") or info.get("agent"), host=socket.gethostname(), root=str(ROOT))
    print(f"── arpp: {'got' if not have else 'updated'} {n} project file{'s' if n != 1 else ''} from the lead "
          f"({want[:8]})", file=sys.stderr)


def local_address(address):
    """host:port, with this machine's own name turned into 127.0.0.1 (it may not resolve here, and the
    lead and the agent can be the same computer)."""
    host, _, port = address.rpartition(":")
    names = {socket.gethostname().lower(), socket.gethostname().split(".")[0].lower(), "localhost"}
    if host.lower() in names or host.split(".")[0].lower() in names:
        return f"127.0.0.1:{port}"
    return address


def bridge_url(address):
    """The git URL that fetches and pushes code through the lead's arpp port (no ssh needed)."""
    cmd = [*arpp_command(), "git-bridge", address, "%S"]
    return "ext::" + " ".join(c.replace(" ", "% ") for c in cmd)


def cmd_git_bridge(args):
    """Used by git (ext:: URL): connect to the lead's arpp port with this machine's token and pipe."""
    import threading as th
    load_env()
    host, _, port = args.address.rpartition(":")
    from .link import dial
    try:
        sock = dial(host, int(port), timeout=15)
    except OSError as e:
        print(f"arpp: can't reach the lead: {e}", file=sys.stderr)
        sys.exit(1)
    f = sock.makefile("rwb")
    f.write(json.dumps({"git": args.service, "token": os.environ.get("ARPP_TOKEN", "")}).encode() + b"\n")
    f.flush()
    reply = json.loads(f.readline() or b"{}")
    if not reply.get("ok"):
        print(f"arpp: {reply.get('error', 'the lead refused')}", file=sys.stderr)
        sys.exit(1)
    sock.settimeout(None)

    def down():
        while True:
            data = f.read1(65536)
            if not data:
                break
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
    t = th.Thread(target=down, daemon=True)
    t.start()
    while True:
        data = sys.stdin.buffer.read1(65536)
        if not data:
            break
        f.write(data)
        f.flush()
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_WR)
    t.join()


def arpp_command():
    exe = TOOL / "arpp.py"
    return [sys.executable, str(exe)] if exe.exists() else [shutil.which("arpp") or "arpp"]


def cmd_connect(args):
    """Set this directory up as a connected copy of the lead's project and start the agent. Also takes an
    invitation code alone (`arpp connect 4K7-QM2`, or CODE@HOST or CODE@LINK on another network); a link alone,
    in a folder that is connected already, is the project's new address."""
    from .link import address_of, dial
    project = None
    if not args.token and "@" not in args.address and address_of(args.address):
        return moved(address_of(args.address), Path(args.dir).expanduser().resolve() if args.dir else Path.cwd())
    if not args.token:
        code, _, where = args.address.partition("@")
        args.address, args.token, project = claim(code, where or None)
    args.address = address_of(args.address) or args.address
    address = local_address(args.address)
    d = Path(args.dir).expanduser().resolve() if args.dir else Path.cwd()
    from .paths import HOME as ARPP_HOME
    if not args.dir and any(d.iterdir()):         # never set up in a folder that holds other things
        name = project or args.address.rpartition(":")[0].split("://")[-1].split(".")[0].lower()
        d = d / f"arpp-{re.sub(r'[^A-Za-z0-9_-]+', '-', name).strip('-') or 'project'}"
    if d in (Path.home().resolve(), ARPP_HOME.resolve()) or ARPP_HOME.resolve() in d.parents:
        raise Fail(f"not in {d}: pick a folder for the project (--dir PATH)")
    d.mkdir(parents=True, exist_ok=True)
    host, _, port = address.rpartition(":")
    print(f"── reaching the lead at {address} ...", flush=True)
    try:
        dial(host, int(port), timeout=6).close()
    except (OSError, ValueError) as e:
        if address_of(address):
            raise Fail(f"can't reach the project: {e}") from None
        raise Fail(f"can't reach the project at {address} ({e}). Its owner's arpp server isn't taking "
                   f"other machines right now: ask them to invite you again (that starts it), or a firewall is "
                   f"in the way.") from None
    fresh = not (d / ".arpp").exists()
    (d / ".arpp").mkdir(parents=True, exist_ok=True)
    r = {"server": address, "token": args.token} | ({"git": args.git} if args.git else {})
    path = d / ".arpp" / "remote.json"
    path.write_text(json.dumps(r, indent=1))
    path.chmod(0o600)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ARPP_") or k == "ARPP_HOME"} | {"ARPP_ROOT": str(d)}
    print("── getting the project and the code ...", flush=True)
    try:
        p = subprocess.run([*arpp_command(), "status"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           text=True, cwd=d, timeout=180)
    except subprocess.TimeoutExpired:
        raise Fail("getting the project took over 3 minutes; is the lead's machine still reachable?") from None
    if p.returncode:
        if fresh:                                 # so the next try starts clean
            shutil.rmtree(d / ".arpp", ignore_errors=True)
        raise Fail(f"connected, but setting up failed:\n{p.stderr.strip()}")
    agent = json.loads(path.read_text()).get("agent")
    from .paths import tmux_session_for
    from .sessions import remember
    remember(d, session=tmux_session_for(d), agent=agent)
    if is_person(agent):                          # a person: the project's console, not an agent
        print(f"joined {address} as {agent[1:]}; {d} follows the project. Open it any time with `arpp` "
              f"(the list of projects) or `arpp console` there.")
        if not args.no_launch and sys.stdin.isatty():
            subprocess.run([*arpp_command(), "console"], env=env, cwd=d)
        return
    print(f"connected {d} to {address} as {agent}; the project and {agent}'s workspace are here. "
          f"Follow the team from here with `arpp watch`.")
    if args.no_launch:
        print(f"start an agent in {d} yourself (it needs no exports there), beginning with `arpp next`, "
              f"or run `arpp launch --loop` in {d}")
        return
    launch = [*arpp_command(), "launch", "--loop"] + (["--runtime", args.runtime] if args.runtime else [])
    p = subprocess.run(launch, env=env, cwd=d)
    if p.returncode:
        raise Fail("launching failed (see above); fix it and run `arpp launch --loop` there")


def moved(address, d):
    """The project's owner shares it at a new link: this folder follows it there."""
    from .link import dial
    path = d / ".arpp" / "remote.json"
    if not path.exists():
        raise Fail("to join you also need a code: arpp connect CODE@LINK. (A link alone is for a folder that has "
                   "joined already: run it there)")
    r = json.loads(path.read_text())
    host, _, port = address.rpartition(":")
    try:
        with dial(host, int(port), timeout=10) as sock:
            f = sock.makefile("rwb")
            f.write(json.dumps({"op": "hello", "token": r.get("token", "")}).encode() + b"\n")
            f.flush()
            reply = json.loads(f.readline() or b"{}")
    except (OSError, ValueError) as e:
        raise Fail(f"can't reach the project there: {e}") from None
    if not reply.get("ok"):                       # another project's link: keep the old address
        raise Fail(f"that link isn't this project's: {reply.get('error', 'no answer')}")
    r["server"] = address
    if str(r.get("git", "")).startswith("ext::"):         # the code came through the old address
        r.pop("git")
    path.write_text(json.dumps(r, indent=1))
    path.chmod(0o600)
    print(f"{d} now follows the project at {host}")


def shared_summary(cfg):
    """One line on what other machines get, so nothing is shared by surprise."""
    commit = project_commit(cfg)
    rows = [r.split(None, 4) for r in history.git("ls-tree", "-r", "-l", commit).splitlines()]
    size = sum(int(r[3]) for r in rows if r[3].isdigit())
    big = sorted(rows, key=lambda r: -int(r[3]) if r[3].isdigit() else 0)[:3]
    return (f"Shared with connected machines: {len(rows)} project files, {size / 1e6:.1f} MB (largest: "
            + ", ".join(f"{r[4]} {int(r[3]) / 1e6:.1f} MB" for r in big) + "). Everything but .arpp/ and work/, "
            "minus .gitignore and [git] exclude (default: .env files and keys); check nothing secret is in it.")


def enable_listen(link=False):
    """Let other machines connect: [server] listen = "0.0.0.0:8766" in arpp.toml (if it isn't set). link: only
    through a shared link, so the port is open to this computer alone. True if it changed something."""
    import re
    from .paths import CONFIG
    text = CONFIG.read_text()
    new = 'listen = "127.0.0.1:8766"' if link else 'listen = "0.0.0.0:8766"'
    if not link:                                  # so far only through a link: now the network too
        text = re.sub(r'^listen = "127\.0\.0\.1:8766"', 'listen = ""', text, count=1, flags=re.M)
    if re.search(r'^listen = "[^"]+"', text, re.M):
        return False
    if re.search(r'^listen = ""', text, re.M):
        text = re.sub(r'^listen = ""', new, text, count=1, flags=re.M)
    elif re.search(r"^\[server\]", text, re.M):
        text = re.sub(r"^\[server\]\n", f"[server]\n{new}\n", text, count=1, flags=re.M)
    else:
        text += f"\n[server]\n{new}\n"
    CONFIG.write_text(text)
    return True


def listen_port(cfg):
    listen = cfg["server"]["listen"]
    return int(listen.rpartition(":")[2]) if listen else None


def accepting(port, host="127.0.0.1"):
    try:
        socket.create_connection((host, port), timeout=1).close()
        return True
    except OSError:
        return False


def ensure_listening(link=False):
    """After inviting someone or adding an agent elsewhere: [server] listen set, and a server running here
    that takes connections on it (started, or restarted if it doesn't listen yet). Returns what it did."""
    import time
    from . import server
    from .config import load_config
    from .onboarding import tmux_open
    from .paths import ARPP, tmux_session_for
    changed = enable_listen(link)
    cfg = load_config()
    port = listen_port(cfg)
    if not changed and server.running() and accepting(port):
        return ""
    did = "started"
    if server.running():                        # running, but without the port: restart it
        server.stop()
        for _ in range(50):
            if not server.running():
                break
            time.sleep(0.1)
        did = "restarted"
    tmux_open(tmux_session_for(ROOT), "server", f"cd {shlex.quote(str(ROOT))} && {ARPP} serve")
    for _ in range(80):
        if accepting(port):
            return f"{did} arpp serve, taking other machines on port {port}" + (" (set in arpp.toml)" if changed else "")
        time.sleep(0.1)
    raise Fail(f"arpp serve didn't start listening on port {port}; see its window (tmux, window 'server')")


def find_by_code(code, where=None, wait=2.5):
    """[(host, port, project)] of arpp servers that may hold invitation `code`: `where` (HOST[:PORT]) if
    given, else whoever answers on this network (and this machine)."""
    import time
    from .server import DISCOVERY_PORT
    if where:
        from .link import address_of
        if address_of(where):
            host, _, port = address_of(where).rpartition(":")
            return [(host, int(port), "")]
        host, _, port = where.partition(":")
        return [(local_address(f"{host}:{port or 8766}").rpartition(":")[0], int(port or 8766), host)]
    from .paths import HOME
    found = {}
    for f in sorted((HOME / "listening").glob("*.json")):     # servers on this machine left a note
        try:
            note = json.loads(f.read_text())
            if accepting(int(note["port"])):
                found[("127.0.0.1", int(note["port"]))] = note.get("project", "")
        except (OSError, ValueError, KeyError):
            continue
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.3)
    end = time.time() + wait
    while time.time() < end:
        for target in (("255.255.255.255", DISCOVERY_PORT), ("127.0.0.1", DISCOVERY_PORT)):
            with contextlib.suppress(OSError):
                s.sendto(b'{"arpp": "find"}', target)
        try:
            while True:
                data, addr = s.recvfrom(512)
                reply = json.loads(data)
                if reply.get("arpp") == "here":
                    found[(addr[0], int(reply["port"]))] = reply.get("project", "")
        except (OSError, ValueError):
            pass
        if found:
            break
    s.close()
    return [(h, p, name) for (h, p), name in found.items()]


def claim(code, where=None):
    """Trade an invitation code for (address, token, name), asking the servers find_by_code finds."""
    from .people import norm_code
    if len(norm_code(code)) != 6:
        raise Fail(f"{code!r} isn't an invitation code (like 4K7-QM2)")
    from .link import dial, is_link
    print("── reaching the project ..." if where else "── looking for the project on this network ...", flush=True)
    servers = find_by_code(code, where)
    errors = []
    for host, port, project in servers:
        try:
            with dial(host, port, timeout=6) as sock:
                f = sock.makefile("rwb")
                f.write(json.dumps({"op": "claim", "code": code}).encode() + b"\n")
                f.flush()
                reply = json.loads(f.readline() or b"{}")
        except (OSError, ValueError) as e:
            errors.append(str(e) if is_link(host) else f"{host}:{port}: {e}")
            continue
        if reply.get("ok"):
            print(f"── found {project or host} at {host}:{port}", flush=True)
            return f"{host}:{port}", reply["result"]["token"], project or reply["result"].get("project") or host
        errors.append(f"{project or host}: {reply.get('error')}")
    if not servers:
        raise Fail("no arpp project on this network is waiting for an invitation code. From elsewhere, ask the "
                   "owner to invite you by link: arpp connect CODE@LINK")
    raise Fail("that code didn't work: " + "; ".join(errors))


def is_person(agent):
    return bool(agent) and agent.startswith("@")


def connect_line(cfg, token):
    """What `arpp remote` prints for the other machine."""
    listen = cfg["server"]["listen"] or "<this-host>:<listen-port>"
    host, _, port = listen.rpartition(":")
    if host in ("", "0.0.0.0", "::", "[::]"):
        host = socket.gethostname()
    return f"arpp connect {host}:{port} {token}"            # the code comes through the same port
