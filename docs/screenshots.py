#!/usr/bin/env python3
"""The README's pictures of the console, taken from a made-up project, so they can be renewed after every change:

  python3 docs/screenshots.py [NAME ...]        needs tmux and Google Chrome; opens no window

The sample team lives in a temporary folder with its own home, so no real login, account or project shows up, and
stand-ins for the agents' programs make sure that nothing is asked or paid.
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "docs" / "img" / "screens"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
W = 112
TEAM = [  # name, role, runtime, account, model; whose agents they are is in PEOPLE
    ("lead", "lead", "claude-once", "", "claude-opus-5-6"), ("alice", "developer", "claude-once", "second", "claude-sonnet-5-6"),
    ("bob", "developer", "codex-once", "", "gpt-6-sol"), ("gina", "reviewer", "gemini-once", "", ""),
]
PEOPLE = {"mara": ("manage", [("finn", "developer"), ("rita", "reviewer")]), "tom": ("contribute", [("otto", "developer")])}
TASKS = [("unordered lists: lines starting with '- ' or '* '", "lists"), ("links: [text](url), with emphasis in the text", "inline"),
         ("inline code spans with backticks", "code"), ("fenced code blocks, keeping blank lines", "blocks"),
         ("escape & < > everywhere, and quotes in link hrefs", "escaping"), ("blockquotes: lines starting with '> '", "quotes"),
         ("horizontal rules: a line of three or more dashes", "rules"), ("strikethrough: ~~text~~", "strike")]
RESEARCHERS = [("lead", "lead", "claude-once", "", "claude-opus-5-6"), ("alice", "researcher", "claude-once", "second", "claude-sonnet-5-6"),
               ("bob", "researcher", "codex-once", "", "gpt-6-sol"), ("gina", "researcher", "gemini-once", "", "")]
STEPS = [("alice", "alice-uncross", "local-search", "2-opt", "the first tours cross themselves, and every crossing is a detour", "2-opt: replace two edges by two shorter ones"),
         ("bob", "bob-move-cities", "local-search", "or-opt", "single cities are left over and visited much too late", "or-opt: move one to three cities in a row to a better place"),
         ("alice", "alice-kicks", "kicks", "restarts", "the repair stops early and leaves most of the time unused", "swap two small pieces, repair, keep it if it's shorter; until time is up")]
RESOURCES = '''
[resources.laptop]
kind = "local"
agents = ["alice", "bob"]
cores = 4

[resources.google]
kind = "gcloud"
agents = ["alice", "bob", "lead"]
project = "hack-night"
machine = "t2d-standard-8"
cores = 8
price = 0.37
limit = 25

[resources.uni]
kind = "slurm"
agents = ["bob"]
host = "uni-cluster"
cores = 8
jobs = 2
'''


class Sample:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="arpp-shots-", dir="/tmp")).resolve()
        self.p, self.home = self.tmp / "hack-night", self.tmp / "home"
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        for tool in ("claude", "codex", "gemini", "agy", "opencode", "gcloud", "ssh"):
            (bin_ / tool).write_text("#!/bin/sh\nexit 1\n")
            (bin_ / tool).chmod(0o755)
        (bin_ / "arpp").write_text(f'#!/bin/sh\nexec {sys.executable} {REPO}/arpp.py "$@"\n')
        (bin_ / "arpp").chmod(0o755)
        self.env = {"PATH": f"{bin_}:{os.environ['PATH']}", "HOME": str(self.home), "ARPP_HOME": str(self.home / ".arpp"), "TERM": "xterm-256color",
                    "COLORTERM": "truecolor", "LANG": "en_US.UTF-8", "TMUX_TMPDIR": str(self.tmp), "ARPP_NO_INSTALL": "1", "USER": "you", "SHELL": "/bin/sh",
                    "GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "x@example.com", "GIT_COMMITTER_NAME": "x", "GIT_COMMITTER_EMAIL": "x@example.com"}

    def run(self, *cmd, ok=True):
        p = subprocess.run(cmd, cwd=self.p, env=self.env, capture_output=True, text=True, timeout=60)
        if ok and p.returncode:
            raise SystemExit(f"{cmd}\n{p.stdout}{p.stderr}")
        return p.stdout

    def arpp(self, who, *args):
        return self.run("arpp", "--as", who, *args)

    def change(self, who, name, task, line):
        """One finished change: started, edited, checked and handed to the lead."""
        self.arpp(who, "start", name, "--task", str(task))
        f = self.p / "work" / who / "md.py"
        f.write_text(f.read_text().replace("    return text\n", f"    {line}\n    return text\n", 1))
        self.arpp(who, "check", name)
        self.arpp(who, "handoff", name, "--to", "lead", "done: works on every example in SPEC.md")

    def begin(self, example, members, more=""):
        """A copy of an example project with this team, and how much of each login is used."""
        shutil.copytree(REPO / "examples" / example, self.p)
        (self.home / ".arpp" / "usage").mkdir(parents=True)
        (self.home / ".arpp" / "accounts" / "claude-second").mkdir(parents=True)
        now = time.time()
        for k, short, week in (("claude", 62, 41), ("claude-second", 18, 9), ("codex", 35, 52)):
            (self.home / ".arpp/usage" / f"{k}.json").write_text(json.dumps(
                {"short": [short, now + 7400], "week": [week, now + 3.2 * 86400], "at": now}))
        toml = (self.p / "arpp.toml").read_text()
        head, runtimes = toml[:toml.index("\n[[agents]]") + 1], toml[toml.index("\n[runtimes]") + 1:]
        team = "".join(f'[[agents]]\nname = "{n}"\nrole = "{r}"\nruntime = "{t}"\n' + (f'account = "{a}"\n' if a else "")
                       + (f'model = "{m}"\n' if m else "") + "\n" for n, r, t, a, m in members)
        runtimes = runtimes.replace("[runtimes]\n", '[runtimes]\ngemini-once = "gemini -p {prompt_q}"\n', 1).rstrip() + "\n"
        (self.p / "arpp.toml").write_text(head + team + runtimes + more)
        self.arpp("lead", "init")
        for n, r, *_ in members[1:]:
            self.arpp(n, "join", "--role", r)

    def build(self):
        self.begin("markdown", TEAM, RESOURCES)
        now = time.time()
        for _, agents in PEOPLE.values():
            for n, r in agents:
                self.arpp(n, "join", "--role", r)
        for t, area in TASKS:
            self.arpp("lead", "task", t, "--area", area)
        self.change("alice", "alice-code-spans", 3, 'text = re.sub(r"`(.+?)`", r"<code>\\1</code>", text)')
        self.arpp("gina", "review", "alice-code-spans", "approve", "nothing inside the backticks is formatted")
        self.arpp("lead", "accept", "alice-code-spans")
        self.change("finn", "finn-links", 2, 'text = re.sub(r"\\[(.+?)\\]\\((.+?)\\)", r\'<a href="\\2">\\1</a>\', text)')
        self.arpp("rita", "review", "finn-links", "approve", "links work, also with emphasis")
        self.arpp("lead", "accept", "finn-links")
        self.change("otto", "otto-strike", 8, 'text = re.sub(r"~~(.+?)~~", r"<del>\\1</del>", text)')
        self.arpp("gina", "review", "otto-strike", "approve", "also right next to bold text")
        for who, name, task in (("bob", "bob-lists", 1), ("alice", "alice-fences", 4), ("finn", "finn-quotes", 6)):
            self.arpp(who, "start", name, "--task", str(task))
        (self.p / ".arpp" / "people.json").write_text(json.dumps(
            {n: {"digest": "-", "level": level, "agents": [a for a, _ in agents], "seen": now} for n, (level, agents) in PEOPLE.items()}))
        runs = self.p / ".arpp" / "runs"
        for i, (who, folder, cores, place, state, ago) in enumerate((("alice", "speed-before", 4, "google", "done", 95), ("bob", "fuzz-links", 8, "uni", "running", 70),
                ("alice", "speed-after", 4, "google", "running", 42), ("alice", "fuzz-fences", 4, "google", "running", 12), ("bob", "big-files", 2, "laptop", "running", 5)), 1):
            (runs / f"r{i}" / "out").mkdir(parents=True)
            began = now - ago * 60
            (runs / f"r{i}" / "run.json").write_text(json.dumps({"id": f"r{i}", "agent": who, "folder": f"work/{who}/{folder}", "cores": cores, "hours": 2, "on": "",
                "state": state, "place": place, "at": began, "started": began, "began": began, **({"ended": now - 1800} if state == "done" else {})}))
        (runs / "machines.json").write_text(json.dumps({"google": [{"vm": "x", "at": now - 6000, "until": now + 9e4, "price": 0.37}]}))
        self.windows(TEAM)

    def windows(self, members):
        """Make it look as if the agents run."""
        # no server runs here, so the console is told that the invited people are connected
        (self.tmp / "online.py").write_text(f"""import json, sys, time
sys.path.insert(0, {str(REPO)!r})
from arpp import cli
from arpp.core import tui
refresh = tui.Data.refresh
def connected(self, *a, **k):
    got = refresh(self, *a, **k)
    self.people = [{{**p, "seen": time.time()}} for p in self.people]
    return got
tui.Data.refresh = connected
cli.main()
""")
        session = self.run(sys.executable, "-c", f"import sys; sys.path.insert(0, {str(REPO)!r})\nfrom arpp.core.paths import ROOT, tmux_session_for\nprint(tmux_session_for(ROOT))").strip()
        for i, n in enumerate(["runs", *[t[0] for t in members]]):
            self.run("tmux", "-f", "/dev/null", *(("new-session", "-d", "-s", session) if i == 0 else ("new-window", "-d", "-t", session)), "-n", n, "sleep 100000")

    def shot(self, name, keys, height):
        """Type `keys` into a fresh console and take its picture."""
        t = ("tmux", "-L", "shot", "-f", "/dev/null")
        self.run(*t, "new-session", "-d", "-s", "c", "-x", str(W), "-y", str(height), f"env -u TMUX -u TMUX_PANE {sys.executable} {self.tmp}/online.py console; sleep 9")
        time.sleep(4)
        for k in keys:
            self.run(*t, "send-keys", "-t", "c", *(("-l", k[1:]) if k.startswith("=") else (k,)))
            time.sleep(1.2)
        text = self.run(*t, "capture-pane", "-e", "-p", "-t", "c")
        self.run(*t, "kill-server", ok=False)
        picture(text, OUT / f"{name}.png", height)
        return re.sub(r"\x1b\[[\d;:]*m|\x1b\(B", "", text)

    def close(self):
        for extra in ((), ("-L", "shot")):
            subprocess.run(["tmux", *extra, "kill-server"], env=self.env, capture_output=True)
        shutil.rmtree(self.tmp, ignore_errors=True)


class Research(Sample):
    """examples/tsp with a small team. The team is made up; the programs and their scores are real (docs/tsp_steps.py)."""
    def __init__(self):
        super().__init__()
        self.p = self.tmp / "short-tours"

    def plan(self, who, name, area, tags, why, change):
        self.arpp(who, "prereg", name, "--area", area, "--tags", tags, "--hypothesis", why, "--change", change, "--criteria", "the mean gets at least 0.5% shorter")

    def build(self):
        from tsp_steps import text
        self.begin("tsp", RESEARCHERS)
        for step, (who, name, area, tags, why, change) in enumerate(STEPS, 1):
            self.plan(who, name, area, tags, why, change)
            (self.p / "work" / who / "solve.py").write_text(text(step))
            print(self.arpp(who, "eval", name).splitlines()[0])
            if step == 1:                      # one that doesn't work, tried at the same time
                self.plan("gina", "gina-random-start", "construction", "start", "a random start leaves the repair more freedom", "start from a shuffled tour")
                f = self.p / "work" / "gina" / "solve.py"
                f.write_text(text(1).replace("    pos = [0] * n\n", "    rng.shuffle(tour)\n    pos = [0] * n\n", 1))
                self.arpp("gina", "eval", "gina-random-start")
                self.arpp("gina", "reject", "gina-random-start", "longer tours than from the nearest neighbour", "--lesson", "a good start matters while the repair is simple")
            self.arpp(who, "handoff", name, "--to", "lead", "ready")
            self.arpp("lead", "accept", name)
        self.plan("gina", "gina-wider-kicks", "kicks", "kicks", "larger pieces escape more dead ends on the clustered maps", "swap pieces of up to 60 cities")
        self.windows(RESEARCHERS)


ANSI = ["#45475a", "#f38ba8", "#a6da95", "#f5d9a0", "#8aadf4", "#c6a0f6", "#8bd5ca", "#d5d9e6"]


def color(n):
    if n < 16:
        return ANSI[n % 8] if n != 8 else "#7a7d8c"
    if n > 231:
        return "#" + f"{8 + (n - 232) * 10:02x}" * 3
    n -= 16
    return "#" + "".join(f"{0 if x == 0 else 55 + 40 * x:02x}" for x in (n // 36, n // 6 % 6, n % 6))


def picture(text, out, height):
    """Terminal text with colors → a PNG in a window frame, drawn by Chrome without opening one."""
    rows, st = [], {}
    for line in text.rstrip("\n").split("\n"):
        row = ""
        for part in re.split(r"(\x1b\[[\d;:]*m)", line.replace("\x1b(B", "")):
            m = re.fullmatch(r"\x1b\[([\d;:]*)m", part)
            if not m:
                if part:
                    fg, bg = st.get("fg", "#d5d9e6"), st.get("bg", "#1e1f2c")
                    fg, bg = (bg, fg) if st.get("rev") else (fg, bg)
                    if st.get("dim"):                                    # only the letters, not what is behind them
                        fg = f"color-mix(in srgb, {fg} 60%, {bg})"
                    css = f"color:{fg};background:{bg}" + (";font-weight:700" if st.get("b") else "")
                    row += f'<span style="{css}">{html.escape(part)}</span>'
                continue
            c = [int(x or 0) for x in re.split("[;:]", m[1])] or [0]
            while c:
                x = c.pop(0)
                if x == 0:
                    st = {}
                elif x in (1, 2, 7):
                    st[{1: "b", 2: "dim", 7: "rev"}[x]] = True
                elif x in (22, 27):
                    [st.pop(k, None) for k in (("b", "dim") if x == 22 else ("rev",))]
                elif x in (39, 49):
                    st.pop("fg" if x == 39 else "bg", None)
                elif x in (38, 48) and c:
                    k, mode = "fg" if x == 38 else "bg", c.pop(0)
                    if mode == 5:
                        st[k] = color(c.pop(0))
                    else:
                        st[k], c = "#" + "".join(f"{v:02x}" for v in c[:3]), c[3:]
                else:
                    for base, k, add in ((30, "fg", 0), (40, "bg", 0), (90, "fg", 8), (100, "bg", 8)):
                        if base <= x < base + 8:
                            st[k] = color(x - base + add)
        rows.append(f"<div>{row or ' '}</div>")
    w, h = W * 9 + 40, height * 20 + 62
    page = (f"<style>html,body{{margin:0;background:transparent}}#w{{width:{w}px;height:{h}px;background:#1e1f2c;border-radius:10px;overflow:hidden}}"
            "#b{height:34px;background:#2b2d3b;padding-left:18px;display:flex;align-items:center;gap:9px}i{width:12px;height:12px;border-radius:50%}"
            "#t{padding:14px 20px;font:15px/20px 'DejaVu Sans Mono',Menlo,monospace;letter-spacing:-.03px;white-space:pre}#t div{height:20px}span{display:inline-block;height:20px}</style>"
            "<div id=w><div id=b><i style='background:#ff5f57'></i><i style='background:#febc2e'></i><i style='background:#28c840'></i></div>"
            f"<div id=t>{''.join(rows)}</div></div>")
    with tempfile.TemporaryDirectory() as d:
        subprocess.run([CHROME, "--headless=new", f"--user-data-dir={d}", "--hide-scrollbars", "--force-device-scale-factor=2", "--default-background-color=00000000",
                        f"--window-size={w},{h}", f"--screenshot={out}", "data:text/html;charset=utf-8," + urllib.parse.quote(page)], capture_output=True, timeout=60)


SHOTS = {"console": ([], 36), "resources": (["/", "=resources", "Enter"], 20), "usage": (["/", "=usage", "Enter"], 20), "invite": (["/", "=invite", "Enter", "=sam", "Enter"], 22),
         "decide": (["Enter"], 30), "ledger": (["/", "=ledger", "Enter"], 26), "progress": (["/", "=progress", "Enter"], 35)}

if __name__ == "__main__":
    names = sys.argv[1:] or list(SHOTS)
    for kind, mine in ((Sample, [n for n in names if n != "progress"]), (Research, [n for n in names if n == "progress"])):
        if not mine:
            continue
        sample = kind()
        try:
            sample.build()
            for name in mine:
                print(f"== {name}\n{sample.shot(name, *SHOTS[name])}")
        finally:
            sample.close()
