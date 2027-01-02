"""/resources in the console: add a place where agents may run tests, choose who may use it, set its limits."""
from . import resources as res
from .config import load_config
from .util import Fail


def state_of(name, r, runs):
    """A few words for the list: who may use it, what runs there, what it has used."""
    who = ", ".join(r["agents"]) if r["agents"] else "off: no agent may use it"
    live = sum(x.get("place") == name and x["state"] in ("starting", "running") for x in runs)
    used = {"gcloud": lambda: f"about ${res.spent(name, r, runs):.2f} of ${r['limit']:g} used",
            "slurm": lambda: f"{res.spent(name, r, runs):.1f} of {r['total_hours']:g} job hours used"}.get(r["kind"], lambda: "")()
    return " · ".join(x for x in (who, f"{live} running" if live else "", used) if x)


def reload(con):
    con.cfg = load_config()


def view(con):
    while True:
        try:
            reload(con)
        except Fail as e:
            con.say(str(e), 1)
            return
        places, runs = con.cfg["resources"], res.every()
        options = [(("place", n), f"{n} ({res.KINDS[r['kind']]['label']})", state_of(n, r, runs)) for n, r in places.items()]
        options += [(("add", ""), "+ add a place", "this computer, Google Cloud, a cluster, any computer with ssh")]
        if runs:
            count = {w: sum(x["state"] in st for x in runs) for w, st in (("running", ("starting", "running")), ("waiting", ("waiting",)),
                                                                         ("finished", ("done", "failed", "stopped")))}
            options.append((("runs", ""), "see all tests", ", ".join(f"{n} {w}" for w, n in count.items() if n)))
        pick = con.dlg.choose("Resources: where may agents run tests?", options, filter_=False,
                              help_="Agents hand in a test, arpp runs it there and brings the results back. They never see your logins.")
        if pick is None or not isinstance(pick, tuple):
            return
        what, name = pick
        if what == "add":
            add(con)
        elif what == "runs":
            con.page("Tests", [], live=lambda: [[(res.describe(x), "")] for x in reversed(res.every()[-200:])], follow=False)
        else:
            one(con, name)


def saved(con, name, r, text):
    try:
        res.write(name, r)
        reload(con)
    except (Fail, OSError) as e:
        con.say(str(e), 1)
        return False
    started = res.ensure_runner(con.cfg)
    con.say(text + (" · the runner started" if started else ""), 2)
    return True


def who_may(con, name, r):
    names = [a["name"] for a in con.cfg["agents"]]
    if not names:
        con.say("there are no agents yet: add one first", 3)
        return
    risk = {"local": "Their tests run shut into their own folder: no network, nothing of your home folder.",
            "gcloud": f"Their tests run on a machine of their own, for at most ${r.get('limit', 0):g} in all.",
            }.get(r["kind"], "Their tests run with the rights of your account there: they could read or change its files.")
    on = con.dlg.ticks(f"{name}: which agents may use it?", [(n, n, "") for n in names], preselect=r["agents"], yes="save", help_=risk)
    if on is not None:
        saved(con, name, {**r, "agents": on}, f"{name}: " + (", ".join(on) if on else "off, no agent may use it"))


def value(con, name, key, r):
    _, question, kind = {**res.KINDS[r["kind"]]["ask"], **res.KINDS[r["kind"]]["more"]}[key]
    now = r[key] if isinstance(r[key], str) else f"{r[key]:g}"
    got = con.dlg.text(name, question, now)
    if got is None:
        return None
    try:
        return kind(got.strip())
    except ValueError:
        con.say(f"{got!r} isn't a number", 1)
        return None


def add(con):
    kind = con.dlg.choose("Add a place", [(k, v["label"], "") for k, v in res.KINDS.items()], filter_=False)
    if kind not in res.KINDS:
        return
    short = {"local": "here", "gcloud": "google", "slurm": "cluster", "ssh": "other"}[kind]
    n, name = 1, short
    while name in con.cfg["resources"]:
        n += 1
        name = f"{short}{n}"
    r = {"kind": kind, "agents": [], **{k: v[0] for k, v in {**res.KINDS[kind]["ask"], **res.KINDS[kind]["more"]}.items()}}
    for key in [*res.KINDS[kind]["ask"], *(["limit"] if kind == "gcloud" else ["cores"])]:
        v = value(con, name, key, r)
        if v is None:
            return
        r[key] = v
    if saved(con, name, r, f"{name} added"):
        test(con, name)
        who_may(con, name, con.cfg["resources"][name])


def test(con, name):
    con.say(f"{name}: checking ...")
    con.draw()
    ok, text = res.check(name, con.cfg["resources"][name])
    con.say(f"{name}: {text}", 2 if ok else 1)


def one(con, name):
    while name in con.cfg["resources"]:
        r = con.cfg["resources"][name]
        keys = {**res.KINDS[r["kind"]]["ask"], **res.KINDS[r["kind"]]["more"]}
        options = [("who", "which agents may use it", ", ".join(r["agents"]) or "none")]
        options += [(k, q, str(r[k]) or "-") for k, (_, q, _) in keys.items()]
        options += [("check", "check that it works", ""), ("remove", "take it out of the list", "")]
        pick = con.dlg.choose(f"{name} ({res.KINDS[r['kind']]['label']})", options, filter_=False, help_=state_of(name, r, res.every()))
        if pick is None:
            return
        if pick == "who":
            who_may(con, name, r)
        elif pick == "check":
            test(con, name)
        elif pick == "remove":
            if con.dlg.confirm(f"Take {name} out?", "No new tests start there, and what runs there is ended.\n"
                               "A cloud machine is deleted. Results already fetched stay.", "take it out"):
                saved(con, name, None, f"{name} is out")
                return
        elif pick in keys:
            v = value(con, name, pick, r)
            if v is not None:
                saved(con, name, {**r, pick: v}, f"{name}: {pick} = {v}")
