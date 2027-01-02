"""Where agents may run tests: this computer, a Google Cloud machine, a Slurm cluster, any computer reached by ssh.

  arpp run FOLDER [--cores N] [--hours H] [--on NAME]   an agent hands in a folder with a run.sh
  arpp runs [ID] [--wait] [--stop]                      its tests: where they run and where the results are
  arpp runner                                           (started by arpp) sends, watches and fetches them

The places are [resources.NAME] sections in arpp.toml, which only a person changes (/resources in the console).
`agents` lists who may use a place; without it nobody may. Agents never see a login: the runner is a process of the
person who runs the project and uses that person's gcloud, ssh and Slurm access. What runs there is the agent's code:
on this computer it is shut into its own folder without network or the home folder; on a cluster or an ssh computer
it has the rights of the account used there.

A test is copied when it is handed in, so later edits don't change it. Everything about it is in .arpp/runs/ID/:
run.json (state), files/ (the copy), out/ (results, renewed while it runs).
"""
import fcntl
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

from .paths import ROOT, STATE
from .util import Fail

RUNS = STATE / "runs"
MAX_BYTES = 200_000_000
POLL = float(os.environ.get("ARPP_RUN_POLL", 30))
RETRY = 600                                                       # seconds until a place that wasn't ready is tried again
SAFE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@:/=-]*")           # names that end up in a command: never an option or a shell sign
# what each kind of place can be told: key -> (default, question, type). The first ones have to be answered.
LIMITS = {"cores": (2, "how many cores may be used at once", int), "hours": (4, "longest time for one test, in hours", float)}
KINDS = {
    "local": {"label": "this computer", "ask": {}, "more": {
        **LIMITS, "battery": (30, "start nothing while the battery is below this percentage", int)}},
    "gcloud": {"label": "Google Cloud", "ask": {
        "project": ("", "the project's ID (as `gcloud projects list` shows it)", str)}, "more": {
        "zone": ("europe-west4-a", "zone", str), "machine": ("t2d-standard-4", "machine type (the number is its cores)", str),
        "cores": (4, "its cores", int), "hours": (4, "longest time for one test, in hours", float),
        "price": (0.19, "its price per hour in dollars", float), "limit": (20, "spend at most this much, in dollars", float)}},
    "slurm": {"label": "Slurm cluster", "ask": {
        "host": ("", "its name for ssh (as in `ssh NAME`; signing in must work without a password)", str)}, "more": {
        **LIMITS, "jobs": (1, "how many jobs at once", int), "total_hours": (100, "job hours in total", float),
        "options": ("", "extra #SBATCH options, e.g. --account=x --gpus=1", str)}},
    "ssh": {"label": "another computer, by ssh", "ask": {
        "host": ("", "its name for ssh (as in `ssh NAME`; signing in must work without a password)", str)}, "more": dict(LIMITS)},
}


# ---------------------------------------------------------------- settings

def load(raw):
    """{name: settings} from arpp.toml's [resources.*], with defaults and checked."""
    out = {}
    for name, given in (raw.get("resources") or {}).items():
        where = f"[resources.{name}]"
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", name):
            raise Fail(f"{where}: a name is letters, digits, - and _")
        if not isinstance(given, dict) or given.get("kind") not in KINDS:
            raise Fail(f"{where}: kind must be one of {', '.join(KINDS)}")
        keys = {**KINDS[given["kind"]]["ask"], **KINDS[given["kind"]]["more"]}
        r = {"kind": given["kind"], "agents": given.get("agents", []), "setup": given.get("setup", "")}
        for k, (default, _, kind) in keys.items():
            v = given.get(k, default)
            if kind is str and not isinstance(v, str) or kind is not str and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
                raise Fail(f"{where}: {k} = {v!r} isn't valid")
            r[k] = v
        for k in ("host", "project", "zone", "machine"):
            if k in r and not SAFE.fullmatch(r[k]):
                raise Fail(f"{where}: {k} = {r[k]!r} isn't valid")
        if any(not SAFE.fullmatch(x.lstrip("-")) for x in r.get("options", "").split()):
            raise Fail(f"{where}: options may hold only words like --gpus=1")
        if not isinstance(r["agents"], list) or not all(isinstance(a, str) for a in r["agents"]):
            raise Fail(f"{where}: agents must be a list of names")
        if r["cores"] < 1:
            raise Fail(f"{where}: cores must be 1 or more")
        if r["kind"] == "gcloud" and not r["price"] > 0:
            raise Fail(f"{where}: price must be above 0, or the spending limit can't work")
        out[name] = r
    return out


def block(name, r):
    line = lambda k, v: f"{k} = {json.dumps(v, ensure_ascii=False)}\n"
    return f"[resources.{name}]\n" + "".join(line(k, v) for k, v in r.items() if v != "" or k == "host")


def write(name, r):
    """Put the place into arpp.toml (r=None takes it out); everything else in the file stays as it is."""
    import tomllib
    from .paths import CONFIG
    text = CONFIG.read_text()
    pat = re.compile(r"^\[resources\." + re.escape(name) + r"\][^\n]*\n(?:(?!\[)[^\n]*(?:\n|$))*", re.M)
    found, new = pat.search(text), block(name, r) + "\n" if r else ""
    text = text[:found.start()] + new + text[found.end():] if found else text.rstrip("\n") + "\n\n" + new
    load(tomllib.loads(text))                                  # never leave a file behind that can't be read
    CONFIG.write_text(text.rstrip("\n") + "\n")


def allowed(cfg, agent):
    """The places this agent (or the agent it works for) may use."""
    return {n: r for n, r in cfg.get("resources", {}).items() if agent.split("/")[0] in r["agents"]}


def line_for(cfg, agent):
    """One line for an agent's start: how it runs tests elsewhere, or ""."""
    may = allowed(cfg, agent)
    if not may:
        return ""
    from .paths import ARPP
    where = ", ".join(f"{n} ({KINDS[r['kind']]['label']}, {r['cores']} cores, up to {r['hours']:g} h a test)" for n, r in may.items())
    return (f"You may run tests on: {where}. Hand in a folder with a run.sh: `{ARPP} --as {agent} run FOLDER --cores N --hours H`. "
            f"Details: `{ARPP} help resources`.")


# ---------------------------------------------------------------- the tests

def read(rid):
    return json.loads((RUNS / rid / "run.json").read_text())


def save(run):
    f = RUNS / run["id"] / "run.json"
    tmp = f.with_suffix(f".{os.getpid()}-{threading.get_ident()}")
    tmp.write_text(json.dumps(run, indent=1))
    tmp.replace(f)


def every():
    out = []
    for d in sorted(RUNS.glob("r[0-9]*"), key=lambda p: int(p.name[1:])) if RUNS.exists() else []:
        try:
            out.append(read(d.name))
        except (OSError, ValueError):
            pass
    return out


def hand_in(cfg, agent, folder, cores=1, hours=1.0, on=""):
    """Copy the folder and queue it. → the run."""
    from . import ledger
    if ledger.remote():
        raise Fail("tests can be handed in only on the computer the project runs on")
    may = allowed(cfg, agent)
    if not may:
        raise Fail("you may not use any resource; the human turns them on per agent with /resources")
    if on and on not in may:
        raise Fail(f"you may not use {on!r}; you may use: {', '.join(may)}")
    if cores < 1 or not hours > 0:
        raise Fail("--cores must be 1 or more and --hours above 0")
    fits = [n for n, r in may.items() if (not on or n == on) and cores <= r["cores"] and hours <= r["hours"]]
    if not fits:
        raise Fail("too big: " + "; ".join(f"{n} gives a test up to {r['cores']} cores and {r['hours']:g} h"
                                           for n, r in may.items() if not on or n == on))
    src = Path(folder).resolve()
    if not src.is_dir() or ROOT.resolve() not in src.parents or STATE.resolve() in (src, *src.parents):
        raise Fail("the folder must be inside the project")
    if not (src / "run.sh").is_file():
        raise Fail(f"{folder} has no run.sh (see `arpp help resources`)")
    files, size = [], 0
    for d, dirs, names in os.walk(src):                        # links are left out: they could point anywhere
        dirs[:] = [x for x in dirs if not (Path(d) / x).is_symlink() and x not in ("__pycache__", ".git") and not (Path(d) == src and x == "out")]
        for n in names:
            p = Path(d) / n
            if p.is_symlink() or not p.is_file():
                continue
            files.append(p)
            size += p.stat().st_size
    if size > MAX_BYTES:
        raise Fail(f"the folder holds {size / 1e6:.0f} MB; at most {MAX_BYTES / 1e6:.0f} MB")
    RUNS.mkdir(parents=True, exist_ok=True)
    n = max([int(d.name[1:]) for d in RUNS.glob("r[0-9]*")], default=0) + 1
    while True:
        try:
            (RUNS / f"r{n}").mkdir()
            break
        except FileExistsError:
            n += 1
    d = RUNS / f"r{n}"
    for p in files:
        to = d / "files" / p.relative_to(src)
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, to, follow_symlinks=False)
    (d / "out").mkdir()
    run = {"id": f"r{n}", "agent": agent, "folder": str(src.relative_to(ROOT.resolve())), "cores": cores, "hours": hours, "on": on,
           "state": "waiting", "at": time.time()}
    save(run)
    return run


def spent(name, r, runs=None, now=None):
    """What a place has used: dollars for a cloud machine (estimate: time it existed x price), job hours for a cluster."""
    now = now or time.time()
    if r["kind"] == "gcloud":
        return sum((min(m.get("gone") or now, m["until"]) - m["at"]) / 3600 * m["price"] for m in machines().get(name, []))
    return sum(((x.get("ended") or now) - x["began"]) / 3600 for x in (runs if runs is not None else every())
               if x.get("place") == name and x.get("began"))


def machines():
    try:
        return json.loads((RUNS / "machines.json").read_text())
    except (OSError, ValueError):
        return {}


def save_machines(m):
    tmp = RUNS / "machines.tmp"
    tmp.write_text(json.dumps(m, indent=1))
    tmp.replace(RUNS / "machines.json")


def battery():
    """Percent, or None without one (or when it can't be read)."""
    try:
        if sys.platform == "darwin":
            m = re.search(r"(\d+)%", subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout)
            return int(m[1]) if m else None
        return int(next(Path("/sys/class/power_supply").glob("BAT*/capacity")).read_text())
    except (OSError, ValueError, StopIteration, subprocess.TimeoutExpired):
        return None


def why_not(name, r, run, runs):
    """Why this test can't start there now, or ""."""
    live = [x for x in runs if x.get("place") == name and x["state"] in ("starting", "running")]
    if sum(x["cores"] for x in live) + run["cores"] > r["cores"] * (r["jobs"] if r["kind"] == "slurm" else 1):
        return "no cores free"
    if r["kind"] == "local":
        b = battery()
        if b is not None and b < r["battery"]:
            return f"battery at {b}%"
    if r["kind"] == "slurm":
        if len(live) >= r["jobs"]:
            return "no job free"
        if spent(name, r, [x for x in runs if x not in live]) + sum(x["hours"] for x in live) + run["hours"] > r["total_hours"]:
            return "its hours are used up"
    if r["kind"] == "gcloud":
        m = current(name)
        if m and m["until"] - time.time() < run["hours"] * 3600 + 120:
            return "its machine ends before that" if live else "renew"
        if not m and spent(name, r) + (run["hours"] + 0.5) * r["price"] > r["limit"]:
            return "its spending limit is reached"
    return ""


def current(name):
    """The place's cloud machine that exists now, or None."""
    return next((m for m in reversed(machines().get(name, [])) if not m.get("gone") and m["until"] > time.time()), None)


# ---------------------------------------------------------------- the places

class Place:
    """Runs tests in a folder of their own, over ssh. The other kinds change how commands get there."""

    def __init__(self, name, r):
        self.name, self.r = name, r

    def home(self, run):
        return f"arpp-runs/{re.sub(r'[^A-Za-z0-9_-]', '-', ROOT.name)}-{run['id']}"

    def command(self, script):
        return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", self.r["host"], script]

    def sh(self, script, data=None, timeout=180):
        """(ok, stdout, stderr) of a script there."""
        try:
            p = subprocess.run(self.command(script), input=data if data is not None else b"", capture_output=True, timeout=timeout)
        except (subprocess.TimeoutExpired, OSError) as e:
            return False, b"", str(e).encode()
        return p.returncode == 0, p.stdout, p.stderr

    def prepare(self, run):
        """Get the place itself ready. → "" or what is wrong."""
        return ""

    def start(self, run):
        d = self.home(run)
        ok, _, err = self.sh(f"rm -rf {d} && mkdir -p {d}/out && tar xzf - -C {d}", packed(run), 600)
        if not ok:
            return "couldn't send it: " + err.decode(errors="replace").strip()[-300:]
        ok, out, err = self.sh(self.starter(run, d))
        if not ok:
            return "couldn't start it: " + err.decode(errors="replace").strip()[-300:]
        run["handle"] = out.decode(errors="replace").strip()[-40:]
        return ""

    def starter(self, run, d):
        secs = int(run["hours"] * 3600)
        return (f"cd {d} && (setsid nohup bash -c 'echo $$ > .pid; timeout -k 10 {secs} bash run.sh > out/run.log 2>&1; echo $? > .done' "
                "> /dev/null 2>&1 < /dev/null &)")

    def alive(self, run):
        """A command that prints "alive" while the test exists there."""
        return "[ ! -f .pid ] || kill -0 $(cat .pid) 2>/dev/null && echo alive"

    def look(self, run):
        """Fetch out/. → exit code, None while it runs, "lost" if it is gone without an end, "?" if the place can't be reached."""
        ok, out, err = self.sh(f"cd {self.home(run)} || exit 7; if [ -f .done ]; then echo D$(cat .done) >&2; elif {self.alive(run)} >/dev/null; "
                               f"then echo A >&2; else echo L >&2; fi; [ ! -f .began ] || echo B$(cat .began) >&2; [ $(du -sk out | cut -f1) -lt {MAX_BYTES // 1000} ] && tar czf - out", timeout=600)
        said = re.findall(r"^(A|L|D\d+)$", err.decode(errors="replace"), re.M)
        began = re.search(r"^B(\d+)$", err.decode(errors="replace"), re.M)
        if began and not run.get("began"):                        # a cluster job can wait there for hours first
            run["began"] = min(max(float(began[1]), run["started"]), time.time())
            save(run)
        if not said:
            return "?"
        unpack(run, out)
        return None if said[-1] == "A" else "lost" if said[-1] == "L" else int(said[-1][1:])

    def stop(self, run):
        self.sh(f"s=$(cat {self.home(run)}/.pid) && {{ pkill -TERM -s $s; sleep 2; pkill -KILL -s $s; }}")

    def clean(self, run):
        self.sh(f"rm -rf {self.home(run)}")


class Cluster(Place):
    def starter(self, run, d):
        t = int(run["hours"] * 60) or 1
        head = ["#!/bin/bash", f"#SBATCH --job-name=arpp-{run['id']}", f"#SBATCH --time={t}", "#SBATCH --output=/dev/null"]
        own = self.r["options"].split()                            # some clusters want a fixed number of cores: then it is in the options
        head += [] if any(o.startswith(("--cpus-per-task", "-c")) for o in own) else [f"#SBATCH --cpus-per-task={run['cores']}"]
        head += [f"#SBATCH {o}" for o in own]
        job = "\n".join(head + ["date +%s > .began", "bash run.sh > out/run.log 2>&1", "echo $? > .done", ""])
        return f"cd {d} && printf %s {shlex.quote(job)} > .job.sh && sbatch --parsable .job.sh"

    def number(self, run):
        last = (run.get("handle", "").splitlines() or [""])[-1]     # a greeting may come first
        return re.sub(r"\D.*", "", last) or "0"

    def alive(self, run):
        # the queue not answering isn't the same as the job being gone; files can also arrive a little after its end
        return f"{{ q=$(squeue -j {self.number(run)} -h -o %T 2>&1); [ -n \"$q\" ] && ! echo \"$q\" | grep -qi invalid || {{ sleep 5; [ -f .done ]; }}; }} && echo alive"

    def stop(self, run):
        self.sh(f"scancel {self.number(run)}")


class Cloud(Place):
    """One machine, made when a test needs it, deleted when idle. Google itself deletes it at its latest end, also when
    this computer is off, so the spending limit holds."""
    lock = threading.Lock()

    def g(self, *args):
        return ["gcloud", "compute", *args, "--project", self.r["project"], "--zone", self.r["zone"], "--quiet"]

    def command(self, script):
        m = current(self.name)
        return self.g("ssh", m["vm"] if m else "none", "--command", script)

    def prepare(self, run):
        with Cloud.lock:
            m = current(self.name)
            if m:
                return "" if m.get("ready") else self.set_up(m)
            left = self.r["limit"] - spent(self.name, self.r)
            hours = min(max(12.0, run["hours"] + 0.5), left / self.r["price"])
            if hours < run["hours"]:
                return "its spending limit is reached"
            every_ = machines()
            vm = f"arpp-{re.sub(r'[^a-z0-9]', '', ROOT.name.lower())[:20] or 'run'}-{int(time.time())}"
            m = {"vm": vm, "at": time.time(), "until": time.time() + hours * 3600, "price": self.r["price"], "project": self.r["project"], "zone": self.r["zone"]}
            every_.setdefault(self.name, []).append(m)
            save_machines(every_)                                 # first noted, then made: none is ever forgotten
            p = subprocess.run(self.g("instances", "create", vm, "--machine-type", self.r["machine"], "--image-family", "ubuntu-2404-lts-amd64",
                                      "--image-project", "ubuntu-os-cloud", "--boot-disk-size", "20GB", "--no-service-account", "--no-scopes",
                                      f"--max-run-duration={int(hours * 3600)}s", "--instance-termination-action=DELETE"),
                               capture_output=True, text=True, timeout=600)
            if p.returncode:
                self.remove(m)
                return "Google didn't make the machine: " + " ".join(x for x in p.stderr.splitlines() if "ERROR" in x or "uota" in x)[-300:]
            return self.set_up(m)

    def set_up(self, m):
        setup = self.r["setup"] or "sudo apt-get -qq update && sudo DEBIAN_FRONTEND=noninteractive apt-get -qq install -y g++ make python3-numpy python3-sklearn"
        for _ in range(8):
            if self.sh("echo ready", timeout=60)[0]:
                if not self.sh(f"({setup}) > /tmp/setup.log 2>&1", timeout=900)[0]:
                    return "its setup failed: " + self.sh("tail -c 300 /tmp/setup.log")[1].decode(errors="replace")
                every_ = machines()
                for x in every_.get(self.name, []):
                    x.update(ready=True) if x["vm"] == m["vm"] else None
                save_machines(every_)
                return ""
            time.sleep(8)
        return "the machine doesn't answer"

    def remove(self, m=None):
        """Delete the machine; it counts as gone only when Google says so."""
        m = m or current(self.name)
        if not m:
            return True
        where = ["--project", m["project"], "--zone", m["zone"], "--quiet"]
        p = subprocess.run(["gcloud", "compute", "instances", "delete", m["vm"], *where], capture_output=True, text=True, timeout=600)
        if p.returncode and "was not found" not in p.stderr:
            return False
        every_ = machines()
        for x in every_.get(self.name, []):
            if x["vm"] == m["vm"]:
                x["gone"] = time.time()
        save_machines(every_)
        return True

    def clean(self, run):
        if current(self.name):
            super().clean(run)


class Here(Place):
    """This computer. The test sees only its own folder (not the home folder) and no network."""

    def home(self, run):
        return shlex.quote(str(RUNS.resolve() / run["id"] / "box"))

    def command(self, script):
        return ["bash", "-c", script]

    @staticmethod
    def box(folder):
        """The command that shuts a program into `folder`, or None where that isn't possible."""
        home = str(Path.home().resolve())
        if sys.platform == "darwin" and shutil.which("sandbox-exec"):
            q = json.dumps
            return ["sandbox-exec", "-p", f"(version 1)(allow default)(deny network*)(deny file-write*)(deny file-read* (subpath {q(home)}))"
                    f"(allow file-read-metadata)(allow file-read* file-write* (subpath {q(folder)}))"
                    "(allow file-write* (literal \"/dev/null\") (literal \"/dev/tty\") (regex #\"^/dev/fd/\"))(deny appleevent-send)(deny lsopen)(deny job-creation)"
                    "(deny mach-lookup (global-name \"com.apple.SecurityServer\") (global-name \"com.apple.securityd.xpc\"))"]
        if shutil.which("bwrap"):
            return ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", home, "--bind", folder, folder,
                    "--unshare-net", "--unshare-pid", "--die-with-parent", "--chdir", folder]
        return None

    def prepare(self, run):
        return "" if self.box("/") else "tests can't be shut in on this computer (needs bwrap: install bubblewrap)"

    def start(self, run):
        d = RUNS.resolve() / run["id"] / "box"
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(RUNS / run["id"] / "files", d, symlinks=True)
        (d / "out").mkdir(exist_ok=True)
        (d / "tmp").mkdir(exist_ok=True)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(d), "TMPDIR": str(d / "tmp"), "LANG": os.environ.get("LANG", "C.UTF-8")}
        inner = [*self.box(str(d)), "nice", "-n", "10", "bash", "run.sh"]
        secs = run["hours"] * 3600                                # a small keeper outside the box ends it in time and notes its result
        keeper = ("import os,signal,subprocess,sys\np=subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL,stdout=open('out/run.log','wb'),stderr=subprocess.STDOUT)\n"
                  "try: c=p.wait(float(sys.argv[1]))\nexcept subprocess.TimeoutExpired: c=124\n"
                  "signal.signal(signal.SIGTERM,signal.SIG_IGN)\nopen('../done','w').write(str(c if c>=0 else 128-c))\nos.killpg(0,signal.SIGTERM)\n")
        p = subprocess.Popen([sys.executable, "-c", keeper, str(secs), *inner], cwd=d, env=env, start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run["handle"] = str(p.pid)
        threading.Thread(target=p.wait, daemon=True).start()
        return ""

    def look(self, run):
        d = RUNS / run["id"]
        done = d / "done"
        over = done.exists()
        if (d / "box" / "out").is_dir() and not (d / "box" / "out").is_symlink():
            b = io.BytesIO()
            size = 0

            def plain(x):
                nonlocal size
                size += x.size
                return x if (x.isfile() or x.isdir()) and size < MAX_BYTES else None
            with tarfile.open(fileobj=b, mode="w:gz") as t:
                t.add(d / "box" / "out", arcname="out", filter=plain)
            unpack(run, b.getvalue())
        if over:
            return int(done.read_text() or 1)
        try:
            os.kill(int(run["handle"]), 0)
            return None
        except (OSError, ValueError, KeyError):
            return "lost" if not done.exists() else int(done.read_text() or 1)

    def stop(self, run):
        try:
            os.killpg(int(run["handle"]), signal.SIGKILL)
        except (OSError, ValueError, KeyError):
            pass

    def clean(self, run):
        shutil.rmtree(RUNS / run["id"] / "box", ignore_errors=True)


PLACES = {"local": Here, "gcloud": Cloud, "slurm": Cluster, "ssh": Place}


def packed(run):
    b = io.BytesIO()

    def anyone(x):
        x.uid = x.gid = 0
        x.uname = x.gname = ""
        return x
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for p in sorted((RUNS / run["id"] / "files").iterdir()):
            t.add(p, arcname=p.name, filter=anyone)
    return b.getvalue()


def unpack(run, data):
    """Results come from a machine that ran an agent's code: only plain files, only into out/."""
    if not data:
        return
    d = RUNS / run["id"]
    new = d / "new"
    shutil.rmtree(new, ignore_errors=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            t.extractall(new, members=[m for m in t if m.isfile() or m.isdir()], filter="data")
    except (tarfile.TarError, OSError, EOFError):
        return
    if (new / "out").is_dir():
        shutil.rmtree(d / "out", ignore_errors=True)
        (new / "out").replace(d / "out")
    shutil.rmtree(new, ignore_errors=True)


# ---------------------------------------------------------------- the runner

class Runner:
    def __init__(self):
        self.threads, self.idle = {}, {}

    def say(self, *a):
        print(time.strftime("%H:%M:%S"), *a, flush=True)

    def finish(self, run, state, why=""):
        run.update(state=state, ended=time.time(), **({"why": why} if why else {}))
        save(run)
        self.say(run["id"], run["agent"], state, why)

    def carry(self, run, name, r):
        """One test from start to end, in its own thread."""
        place = PLACES[r["kind"]](name, r)
        try:
            if run["state"] == "starting":
                why = place.prepare(run)
                if why:                                           # the place's trouble, not the test's: another place, or this one later
                    run.update(state="waiting", place=None, avoid={**run.get("avoid", {}), name: [time.time() + RETRY, why]})
                    save(run)
                    return self.say(run["id"], name, "not ready:", why)
                why = place.start(run)
                if why:
                    return self.finish(run, "failed", why)
                run.update(state="running", started=time.time(), queued=r["kind"] == "slurm")
                save(run)
                self.say(run["id"], run["agent"], "runs on", name)
            away = 0
            while True:
                if (RUNS / run["id"] / "stop").exists():
                    place.look(run)
                    place.stop(run)
                    place.clean(run)
                    return self.finish(run, "stopped")
                code = place.look(run)
                away = away + 1 if code == "?" else 0
                if r["kind"] == "gcloud" and code == "?" and not current(name):
                    code = "lost"
                if code not in (None, "?"):
                    place.clean(run)
                    return self.finish(run, "done" if code == 0 else "failed", "" if code == 0 else "it was ended there before it finished"
                                       if code == "lost" else "it took longer than its --hours" if code == 124 else f"run.sh ended with {code}")
                if away == 3:
                    self.say(run["id"], "can't reach", name, "- still trying")
                time.sleep(POLL)
        except Exception as e:                                    # one test must never end the runner
            self.finish(run, "failed", f"{type(e).__name__}: {e}"[:300])

    def step(self, cfg):
        runs = every()
        places = cfg["resources"]
        for run in runs:
            t = self.threads.get(run["id"])
            if run["state"] in ("starting", "running") and not (t and t.is_alive()):      # the runner was restarted
                r = places.get(run.get("place"))
                if not r:
                    self.finish(run, "failed", "its place was taken out of arpp.toml")
                elif run["state"] == "starting":
                    run.update(state="waiting", place=None)
                    save(run)
                else:
                    self.go(run, run["place"], r)
        runs = every()
        for run in runs:
            if run["state"] != "waiting":
                continue
            if (RUNS / run["id"] / "stop").exists():
                self.finish(run, "stopped")
                continue
            may = {n: r for n, r in allowed(cfg, run["agent"]).items()
                   if run["on"] in ("", n) and run["cores"] <= r["cores"] and run["hours"] <= r["hours"]}
            if not may:
                self.finish(run, "failed", "you may no longer use a place it fits on")
                continue
            whys = []
            for name, r in may.items():
                until, before = run.get("avoid", {}).get(name, (0, ""))
                why = before if until > time.time() else why_not(name, r, run, runs)
                if why == "renew":
                    why = "its machine is being renewed" if Cloud(name, r).remove() else "its old machine couldn't be deleted"
                if not why:
                    run.update(state="starting", place=name, wait="")
                    save(run)
                    self.go(run, name, r)
                    break
                whys.append(f"{name}: {why}")
            else:
                if run.get("wait") != "; ".join(whys):
                    run["wait"] = "; ".join(whys)
                    save(run)
        for name in list(machines()):                             # a machine without work costs money for nothing
            m = current(name)
            busy = any(x.get("place") == name and x["state"] in ("starting", "running") for x in every())
            if not m or busy:
                self.idle.pop(name, None)
            elif time.time() - self.idle.setdefault(name, time.time()) > 600 or name not in places:
                if Cloud(name, {**places.get(name, {}), "project": m["project"], "zone": m["zone"]}).remove(m):
                    self.say("deleted the idle machine of", name)

    def go(self, run, name, r):
        t = self.threads[run["id"]] = threading.Thread(target=self.carry, args=(run, name, r), daemon=True)
        t.start()


def lock_runner():
    """The open lock file if no other runner has it, else None."""
    RUNS.mkdir(parents=True, exist_ok=True)
    f = open(RUNS / "runner.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def running():
    f = lock_runner()
    if f:
        f.close()
    return not f


def ensure_runner(cfg, session=None):
    """Start the runner in the project's tmux session if a place is on and none runs yet."""
    if not any(r["agents"] for r in cfg.get("resources", {}).values()) or running():
        return False
    from .onboarding import tmux_open
    from .paths import ARPP, tmux_session_for
    tmux_open(session or tmux_session_for(ROOT), "runs", f"cd {shlex.quote(str(ROOT))} && {ARPP} runner")
    return True


def check(name, r):
    """Is the place reachable? → (ok, text)."""
    if r["kind"] == "local":
        why = Here(name, r).prepare(None)
        return not why, why or "works: tests are shut into their own folder, without network"
    if r["kind"] == "gcloud":
        try:
            p = subprocess.run(["gcloud", "compute", "machine-types", "describe", r["machine"], "--project", r["project"], "--zone", r["zone"],
                                "--format=value(guestCpus)", "--quiet"], capture_output=True, text=True, timeout=60)
        except FileNotFoundError:
            return False, "the gcloud program isn't installed"
        except subprocess.TimeoutExpired:
            return False, "Google doesn't answer"
        if p.returncode:
            return False, " ".join(p.stderr.split())[:300]
        n = int(p.stdout.strip() or 0)
        return n == r["cores"], f"works: {r['machine']} has {n} cores" + ("" if n == r["cores"] else f", but cores is set to {r['cores']}")
    ok, out, err = Place(name, r).sh("command -v sbatch; echo fine", timeout=40)
    if not ok:
        return False, "can't sign in: " + " ".join(err.decode(errors="replace").split())[-200:]
    if r["kind"] == "slurm" and b"sbatch" not in out:
        return False, "signed in, but there is no Slurm (sbatch) there"
    return True, "works"


# ---------------------------------------------------------------- commands

def describe(run):
    ago = lambda t: (f"{(time.time() - t) / 60:.0f} min" if time.time() - t < 5400 else f"{(time.time() - t) / 3600:.1f} h")
    st = run["state"]
    if st == "running" and run.get("queued") and not run.get("began"):
        return f"{run['id']}  {run['agent']}  {run['folder']}  {run['cores']} cores  waits in the queue of {run['place']}"
    text = {"waiting": "waiting" + (f" ({run['wait']})" if run.get("wait") else ""), "starting": f"being sent to {run.get('place')}",
            "running": f"runs on {run.get('place')} since {ago(run.get('began') or run.get('started', run['at']))}"}.get(st, st + (f": {run['why']}" if run.get("why") else ""))
    return f"{run['id']}  {run['agent']}  {run['folder']}  {run['cores']} cores  {text}"


def cmd_run(args, cfg):
    from .permissions import require_agent
    run = hand_in(cfg, require_agent(args), args.folder, args.cores, args.hours, args.on or "")
    print(f"{run['id']} handed in. Results: .arpp/runs/{run['id']}/out/ (renewed while it runs; run.log is what it prints). "
          f"`arpp runs {run['id']} --wait` waits for the end.")
    if not running():
        print("note: the runner isn't running, so nothing starts yet; the human starts it with /resources")


def unread(agent):
    from .reports import inbox_lines
    from .state import replay
    return len(inbox_lines(replay(), agent)) if agent else 0


def cmd_runs(args, cfg):
    from .permissions import require_agent, token_holder
    me = require_agent(args) if token_holder() or getattr(args, "agent", None) else None
    mine = lambda x: not me or x["agent"] == me or x["agent"].startswith(me + "/")
    if not args.id:
        rows = [x for x in every() if mine(x)][-20:]
        print("\n".join(map(describe, rows)) or "no tests yet")
        return
    if not re.fullmatch(r"r\d+", args.id) or not (RUNS / args.id / "run.json").exists() or not mine(read(args.id)):
        raise Fail(f"you have no test {args.id!r}")
    if args.stop:
        if read(args.id)["state"] in ("waiting", "starting", "running"):
            (RUNS / args.id / "stop").touch()
            print(f"{args.id} will be stopped within a minute")
            return
    end, news = time.time() + 3600 * 12, unread(me)
    while args.wait and read(args.id)["state"] in ("waiting", "starting", "running") and time.time() < end:
        if unread(me) > news:                                     # someone who waits for hours must still hear messages
            print("a message came in: read it with `arpp inbox`, then wait again")
            break
        time.sleep(min(POLL, 5))
    print(describe(read(args.id)))
    print(f"results: .arpp/runs/{args.id}/out/")


def cmd_runner(args, cfg):
    from .config import load_config
    lock = lock_runner()
    if not lock:
        raise Fail("a runner is already running")
    runner = Runner()
    runner.say("runner started:", ", ".join(cfg["resources"]) or "no places yet")
    while True:
        try:
            runner.step(load_config())                            # read again: what a person changes counts at once
        except Fail as e:
            runner.say(e)
        time.sleep(min(POLL, 10))


def register(add):
    p = add("run", cmd_run, "hand in a folder with a run.sh to run on a computer the human allowed you to use")
    p.add_argument("folder")
    p.add_argument("--cores", type=int, default=1, help="processes it uses at once (default 1)")
    p.add_argument("--hours", type=float, default=1.0, help="it is ended after this time (default 1)")
    p.add_argument("--on", help="a certain place (default: the first with room)")
    p = add("runs", cmd_runs, "your handed-in tests: where they run, how they ended, where the results are")
    p.add_argument("id", nargs="?")
    p.add_argument("--wait", action="store_true", help="wait until it has ended")
    p.add_argument("--stop", action="store_true", help="stop it")
    add("runner", cmd_runner, "send the agents' tests to the places in arpp.toml (arpp starts this itself)")
