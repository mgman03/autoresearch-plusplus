"""/takeover in the console: who takes over for whom when a login is used up, for every agent on one screen.

An agent's order is a list of {"runtime", "account", "model"}: the first is its own ([[agents]] runtime, account
and model in arpp.toml), the others are its `fallback`. Agents on a provider's API key (OpenRouter, ...) are shown,
but nobody stands in for them.
"""
import contextlib
import curses
import time

from . import runners
from .models import pretty, session_kind, tool_of

SUBSCRIPTIONS = ("claude", "codex", "agy", "gemini")


def login(cfg, c):
    return tool_of(cfg["runtimes"].get(c["runtime"], "")), c.get("account", "")


def order(cfg, name):
    return [{k: c[k] for k in ("runtime", "account", "model")} for c in runners.choices(cfg, name)]


def why_fixed(cfg, name):
    """Why nobody can take over for this agent, or "" if its order can be changed."""
    entry = next(a for a in cfg["agents"] if a["name"] == name)
    command = cfg["runtimes"].get(entry.get("runtime"), "")
    if not command:
        return f"its runtime {entry.get('runtime')!r} isn't defined in arpp.toml"
    if runners.quota_of(command) not in SUBSCRIPTIONS:
        return "nobody takes over: it waits" if tool_of(command) not in ("", "none") else "runs nothing"
    if session_kind(entry["runtime"], command) != "fresh":
        return "one long session: it can't switch (needs a one-shot runtime such as claude-once)"
    return ""


def standins(cfg, name, now):
    """The logins that could be added to this order, as choices. Your own login of a CLI is offered only while
    arpp has none of its own for it: what you log in to must not change what the agents use."""
    entry = next(a for a in cfg["agents"] if a["name"] == name)
    named = runners.accounts()
    every = [*named, *((t, "") for t in SUBSCRIPTIONS if t not in {x for x, _ in named})]
    used = {login(cfg, c) for c in now}
    out = []
    for tool, account in sorted(every):
        same = next((c for c in now if login(cfg, c)[0] == tool), None)       # another login of a CLI it uses already
        web = f"{tool}-web-once" if "-web-" in entry.get("runtime", "") else ""
        runtime = same["runtime"] if same else web if web in cfg["runtimes"] else f"{tool}-once"
        if (tool, account) not in used and runtime in cfg["runtimes"]:
            out.append({"runtime": runtime, "account": account, "model": same["model"] if same else ""})
    return out


def copied(cfg, source, target):
    """`target`'s order with the stand-ins of `source`; its own first login and its models stay."""
    now = order(cfg, target)
    first, old = now[0], {login(cfg, c)[0]: c for c in reversed(now)}
    out = [first]
    for c in source[1:] if login(cfg, source[0]) == login(cfg, first) else source:
        if login(cfg, c) not in [login(cfg, x) for x in out]:
            mine = old.get(login(cfg, c)[0])
            out.append({**c, "runtime": mine["runtime"], "model": mine["model"]} if mine else dict(c))
    return out


def fields(new):
    """The [[agents]] fields that hold this order."""
    short = [{k: v for k, v in c.items() if v} for c in new[1:]]
    return {**new[0], "fallback": [c["runtime"] if list(c) == ["runtime"] else c for c in short]}


def save(con, drafts):
    """Write the changed orders to arpp.toml. → the agents that changed"""
    done = []
    for name, new in drafts.items():
        old = fields(order(con.cfg, name))
        changed = {k: v for k, v in fields(new).items() if v != old[k]}
        if not all(con.set_agent(name, k, v) for k, v in changed.items()):
            break
        if changed:
            done.append(name)
    return done


def view(con):
    """The screen. Changes are a draft until Enter."""
    from .tui import DIM_PAIR, ENTER, SEL, TICK, agent_window, read_key
    sc, scr, cfg = con.sc, con.scr, con.cfg
    names = con.roster()
    if not names:
        con.say("no agents yet", 3)
        return
    names.sort(key=lambda n: bool(why_fixed(cfg, n)))                # those that can be changed first
    with contextlib.suppress(Exception):
        orders = {n: order(cfg, n) for n in names}
    if "orders" not in locals():
        con.say("an agent in arpp.toml uses a runtime that isn't defined", 1)
        return
    saved = {n: [dict(c) for c in o] for n, o in orders.items()}
    row = col = 0
    dim, bold = curses.color_pair(DIM_PAIR), curses.A_BOLD
    states = {}

    def state(c):
        """(short word, text, colour) of a login right now"""
        tool, account = runners.quota_of(cfg["runtimes"][c["runtime"]]), c["account"]
        k = runners.key(tool, account)
        if k not in states or time.time() - states[k][0] > 5:
            off, until = k in runners.turned_off(), runners.used_up(tool, account, cfg["usage"]["switch_at"])
            r = runners.reading(tool, account) or {}
            meters = " · ".join(f"{lbl} {r[w][0]:.0f}% used" for w, lbl in (("short", "5h"), ("week", "week"))
                                if w in r and not (r[w][1] and r[w][1] <= time.time()))
            if off:
                s = "off", "turned off in /usage: skipped", dim
            elif account and not runners.account_dir(tool, account).exists():
                s = "no login", "not logged in: /accounts", curses.color_pair(3)
            elif until:
                s = "used up", f"used up, back in {runners.usage.until(until)}", curses.color_pair(1)
            else:
                s = "", meters, curses.color_pair(2)
            states[k] = (time.time(), s)
        return states[k][1]

    def active(n):
        """(index of the login it runs on, or would start on, or None; running?)"""
        if agent_window(n) in con.data.windows:
            with contextlib.suppress(Exception):
                c = runners.running(cfg, n)[1]
                return next((i for i, x in enumerate(orders[n]) if login(cfg, x) == login(cfg, c)), None), True
        return next((i for i, c in enumerate(orders[n]) if not state(c)[0]), None), False

    def label(c):
        return runners.label(cfg, c)

    def draw():
        h, w = sc.size
        scr.erase()
        sc.topbar("Who takes over when a login is used up", "not saved yet" if orders != saved else "")
        sc.put(1, 1, "Each agent uses the first login in its row that is on and has quota left. Afterwards it goes back.", dim)
        name = names[row]
        detail = len(orders[name]) + 4
        room = max(3, h - 5 - detail)
        start = max(0, min(row - room // 2, len(names) - room))
        wide = max(len(n) for n in names) + 2
        for y, n in enumerate(names[start:start + room], 3):
            on, fixed = n == name, why_fixed(cfg, n)
            x = sc.put(y, 1, "➜ " if on else "  ", bold)
            x = sc.put(y, x, f"{n:<{wide}}", con.style(f"agent:{n}"))
            at, runs = active(n)
            for i, c in enumerate(orders[n]):
                if i:
                    x = sc.put(y, x, " → ", dim)
                word, _, color = state(c)
                attr = curses.color_pair(SEL) | bold if on and i == col and not fixed else \
                    curses.color_pair(2) | bold if i == at else color if word else 0
                x = sc.put(y, x, ("● " if runs and i == at else "") + label(c) + (f" ({word})" if word else ""), attr)
            if fixed:
                sc.put(y, x + 3, fixed, dim)
            elif len(orders[n]) == 1:
                sc.put(y, x + 3, "nobody takes over: it waits", dim)
        y = 3 + min(room, len(names)) + 1
        sc.rule(y, 0, w, name)
        fixed, (at, runs) = why_fixed(cfg, name), active(name)
        for i, c in enumerate(orders[name]):
            word, text, color = state(c)
            on = i == col and not fixed
            line = f"{'➜' if on else ' '} {i + 1}  {label(c):<16} {pretty(c['model']) or 'its default model':<26}"
            x = sc.put(y + 1 + i, 1, line, curses.color_pair(SEL) | bold if on else 0)
            x = sc.put(y + 1 + i, x + 1, text, color)
            if i == at:
                sc.put(y + 1 + i, x + 2, "← runs on this now" if runs else "← would start on this", curses.color_pair(2) | bold)
        end = fixed or "then it waits until the first of these is back"
        sc.put(y + 1 + len(orders[name]), 6, end, dim)
        keys = [("↑↓", "agent")]
        if not fixed:
            keys += [("←→", "login"), ("+", "add"), ("-", "remove"), ("< >", "earlier/later"), ("m", "model"), ("c", "copy to others")]
        keys += [("u", "logins on/off"), ("Enter", "save"), ("Esc", "back")]
        need = sum(len(a) + len(b) + 5 for a, b in keys)
        if need > w:                                     # a narrow window: two lines
            sc.keys(h - 2, 0, keys[:len(keys) // 2])
            sc.keys(h - 1, 0, keys[len(keys) // 2:])
        else:
            sc.keys(h - 1, 0, keys)
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        scr.refresh()

    old_backdrop, con.dlg.backdrop = con.dlg.backdrop, draw           # its dialogs open on top of this screen
    scr.redrawwin()
    try:
        while True:
            scr.timeout(-1)
            name = names[row]
            now, fixed = orders[name], bool(why_fixed(cfg, name))
            col = min(col, len(now) - 1)
            draw()
            k = read_key(scr, -1)
            keyed = runners.has_key(cfg, name)                         # its first entry is an API key: it stays first
            if k == "\x1b":
                if orders == saved or con.dlg.confirm("Leave without saving?", "Your changes to the order are lost.", "leave"):
                    return
            elif k in ENTER:
                break
            elif k == curses.KEY_UP:
                row, col = max(0, row - 1), 0
            elif k == curses.KEY_DOWN:
                row, col = min(len(names) - 1, row + 1), 0
            elif k == "u":
                con.usage_switch()
                states.clear()
            elif fixed:
                continue
            elif k == curses.KEY_LEFT:
                col = max(0, col - 1)
            elif k == curses.KEY_RIGHT:
                col = min(len(now) - 1, col + 1)
            elif k in ("+", "a"):
                more = standins(cfg, name, now)
                if not more:
                    con.dlg.confirm("Nothing to add", "This agent has every login already. /accounts adds another one.", "ok")
                    continue
                pick = con.dlg.choose(f"Who takes over for {name}?", [(i, label(c), state(c)[1]) for i, c in enumerate(more)], filter_=False,
                                      help_="It goes to the end of the row: < and > move it.")
                if pick is not None:
                    now.append(more[pick])
                    col = len(now) - 1
            elif k in ("-", "d", "x") or k == curses.KEY_DC:
                if len(now) > 1 and not (keyed and col == 0):
                    del now[col]
            elif k in ("<", ",", curses.KEY_SLEFT) and col > keyed:
                now[col - 1], now[col] = now[col], now[col - 1]
                col -= 1
            elif k in (">", ".", curses.KEY_SRIGHT) and col + 1 < len(now) and not (keyed and col == 0):
                now[col + 1], now[col] = now[col], now[col + 1]
                col += 1
            elif k == "m":
                model = con.pick_model(f"{name} on {label(now[col])}", login(cfg, now[col])[0], now[col]["model"])
                if model is not None:
                    now[col]["model"] = model
            elif k == "c":
                others = [n for n in names if n != name and not why_fixed(cfg, n)]
                picked = others and con.dlg.ticks(f"Who gets the same stand-ins as {name}?", [(n, n, f"stays first on {label(orders[n][0])}") for n in others],
                                                  help_="Their own first login and their models don't change.", yes="copy")
                for n in picked or []:
                    orders[n] = copied({**cfg, "agents": [{**a, **fields(orders[a["name"]])} if a["name"] in orders else a for a in cfg["agents"]]}, now, n)
    finally:
        con.dlg.backdrop = old_backdrop
        scr.redrawwin()
        scr.timeout(TICK)
    done = save(con, {n: o for n, o in orders.items() if o != saved[n]})
    con._usage_at = 0
    if done:
        con.offer_restart(done)
