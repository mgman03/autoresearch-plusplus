"""Unit tests for splitting run-together words (arpp/text.py).

Run: python3 tests/run.py (all modules in parallel) or python3 -m unittest discover tests
"""
import tempfile
import os
import re
import sys
import time
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from arpp.core import text  # noqa: E402

os.environ.setdefault("ARPP_HOME", tempfile.mkdtemp(prefix="arpp-home-"))   # never the real ~/.arpp


class Tidy(unittest.TestCase):
    def test_another_provider_has_its_own_quota(self):
        from arpp.core import runners
        self.assertEqual(runners.quota_of("codex exec -c model_provider=arpp_openrouter {prompt_q}"), "openrouter")
        self.assertEqual(runners.quota_of("codex exec -c model_provider=arpp_uni {prompt_q}"), "uni")
        self.assertEqual(runners.quota_of("/x/opencode run --pure -m uni/lab/kimi {prompt_q}"), "uni")
        self.assertEqual(runners.quota_of("codex exec -c model_reasoning_effort=low {prompt_q}"), "codex")

    def test_reasoning_level_and_unsaved_sessions(self):
        from arpp.core import models
        cfg = {"usage": {"effort": "medium"}, "runtimes": {"c": "claude -p {prompt_q}", "x": "codex exec {prompt_q}",
               "g": "agy -p {prompt_q}", "own": "claude --effort low -p {prompt_q}"},
               "agents": [{"name": "a", "runtime": "c"}, {"name": "b", "runtime": "x", "effort": "max"},
                          {"name": "g", "runtime": "g", "model": "gemini-helium-high"}, {"name": "o", "runtime": "own"}]}
        self.assertEqual([models.effort_of(cfg, n) for n in "abgo"], ["medium", "xhigh", "high", "low"])
        self.assertEqual(models.effort_flag(models.unsaved(cfg["runtimes"]["c"]), "medium"),
                         "claude -p --no-session-persistence --effort medium {prompt_q}")
        self.assertEqual(models.effort_flag(models.unsaved(cfg["runtimes"]["x"]), "max"),
                         "codex exec --ephemeral -c model_reasoning_effort=xhigh {prompt_q}")
        self.assertEqual(models.effort_flag(cfg["runtimes"]["own"], "high"), cfg["runtimes"]["own"])
        self.assertEqual(models.unsaved("claude {prompt_q}"), "claude {prompt_q}")      # an open one is resumed

    def test_splits_run_together_words(self):
        self.assertEqual(text.tidy("fullriskDijkstra led84ownfueland1error")[0],
                         "full risk Dijkstra led 84 own fuel and 1 error")
        self.assertEqual(text.tidy("avoidRenretaliationwhilecarrying")[0], "avoid Ren retaliation while carrying")

    def test_leaves_clean_text_code_and_labels_alone(self):
        clean = "try 2-opt and a kd-tree on v3 with r2, see map_fallback.cpp"
        self.assertEqual(text.tidy(clean), (clean, []))
        self.assertEqual(text.tidy("see `fooBarBaz()` now")[0], "see `fooBarBaz()` now")
        self.assertIn("v18 five opening", text.tidy("v18fiveopening")[0])      # short labels stay together

    def test_never_changes_numbers(self):
        for t in ("Monolith424vs63, 5deaths132lost66held", "bank48failedonline at 0.649683", "E64-H528 wins3of4"):
            new, _ = text.tidy(t)
            self.assertEqual(Counter(re.findall(r"\d+", t)), Counter(re.findall(r"\d+", new)), new)

    def test_project_vocabulary(self):
        text.learn(words=["Ryth"], identifiers=["DisengageGuard"])
        self.assertEqual(text.tidy("CornersRythopening")[0], "Corners Ryth opening")
        self.assertEqual(text.tidy("use DisengageGuard here")[0], "use DisengageGuard here")


class CliLogin(unittest.TestCase):
    def test_reads_login_state(self):
        from arpp.core import clis
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "codex"), "w") as f:
            f.write('#!/bin/sh\n[ "$1 $2" = "login status" ] && { echo "Not logged in"; exit 1; }\n')
        os.chmod(os.path.join(d, "codex"), 0o755)
        old = os.environ["PATH"]
        os.environ["PATH"] = d + os.pathsep + old
        try:
            clis._cache.clear()
            self.assertEqual(clis.check("codex"), (False, "Not logged in"))
            self.assertFalse(clis.check("no-such-cli-xyz")[0])
            self.assertIsNone(clis.check("echo")[0])
            self.assertEqual(clis.tool_of("/usr/local/bin/claude -p {prompt_q}"), "claude")
        finally:
            os.environ["PATH"] = old
            clis._cache.clear()


class Source(unittest.TestCase):
    def test_no_method_hides_another_of_the_same_class(self):
        import ast
        from arpp import core
        for f in Path(core.__file__).parent.rglob("*.py"):
            for c in ast.walk(ast.parse(f.read_text())):
                if isinstance(c, ast.ClassDef):
                    names = [x.name for x in c.body if isinstance(x, ast.FunctionDef) and not x.decorator_list]
                    self.assertEqual(sorted(names), sorted(set(names)), f"{f.name}: {c.name}")


class Models(unittest.TestCase):
    def test_reads_the_benchmark_page(self):
        from arpp.core import models
        row = ('<tr> <td>1</td> <th scope="row"> <a href="/models/x">{}</a> </th>  <td>Mini</td> <td>{}%</td>'
               ' <td>{}</td> <td>1m</td> </tr>')
        page = "Updated 12/9/2026 " + "".join(row.format(*x) for x in (
            ("A 1", "60.5", "$1.20"), ("A 1 (12/11/26)", "70", "$2"), ("B 2 (02/26)", "5", "-"), ("$(x)", "9", "$1")))
        self.assertEqual(models.parse(page), ({"A 1": 60.5, "B 2": 5.0}, {"A 1": 1.2}, "2026-12-09"))

    def test_ids_and_choices_follow_the_actual_model(self):
        from arpp.core import models
        self.assertEqual(models.model_id("claude", "Claude Opus 5.5"), "claude-opus-5-5")
        self.assertEqual(models.model_id("codex", "GPT-6.1 Sol"), "gpt-6.1-sol")
        picks = models.choices("codex")
        self.assertTrue(picks and all(n.startswith("GPT") for _, n, _ in picks))
        self.assertEqual([v for *_, v in picks], sorted((v for *_, v in picks), reverse=True))
        cfg = {"agents": [{"name": "a", "runtime": "c", "model": "sonnet"}], "runtimes": {"c": "claude {prompt_q}"},
               "models": {}}
        self.assertEqual(models.model_of(cfg, "a"), "claude-sonnet-5-6")
        self.assertEqual(models.pretty("claude-sonnet-5-6"), "Claude Sonnet 5.6")
        # an earlier version's score isn't shown as its own, but still ranks it
        self.assertEqual(models.score({}, "claude-opus-5-9"), (None, None))
        cfg["agents"][0]["model"] = "claude-sonnet-5-9"
        self.assertEqual(models.agent_score(cfg, "a"), models.score({}, "claude-sonnet-5-6")[0])
        self.assertEqual(models.score({}, "nvidia/nemotron-3.5-super-vl:free")[1], "Nemotron 3.5 Super VL")
        self.assertEqual(models.cost_text("nvidia/nemotron-3.5-super-vl:free"), "free")
        self.assertEqual(models.score({}, "claude-sonnet-5-5-20260901")[1], "Claude Sonnet 5.5")


class LastModel(unittest.TestCase):
    def test_a_stopped_agent_shows_what_it_ran_on_last(self):
        import json, tempfile
        from unittest import mock
        from arpp.core import runners
        cfg = {"runtimes": {"c": "claude -p {prompt_q}", "x": "codex exec {prompt_q}"}, "usage": {"switch_at": 90},
               "agents": [{"name": "a", "runtime": "c", "model": "sonnet", "fallback": ["x"]}]}
        run = lambda c, stopped=True: runners.as_running(c, "a", stopped)["agents"][0]["runtime"]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(runners, "STATE", Path(d)):
            self.assertEqual(run(cfg), "c")                                # never ran
            own, other = runners.choices(cfg, "a")
            runners.session_file("a").write_text(json.dumps({"i": 1, "choice": other, "own": own}))
            self.assertEqual(run(cfg), "x")
            changed = {**cfg, "agents": [{**cfg["agents"][0], "model": "opus"}]}
            self.assertEqual(run(changed), "c")                            # changed since: the new setting
            self.assertEqual(run(changed, stopped=False), "x")             # still running: what really runs
            with mock.patch.object(runners, "used_up", lambda tool, *a, **k: tool == "claude"):
                self.assertEqual(runners.as_next(cfg, "a")["agents"][0]["runtime"], "x")

    def test_the_console_follows_changes_in_arpp_toml(self):
        import os, tempfile
        from unittest import mock
        from arpp.core import config, paths, tui
        from arpp.core.models import model_of
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "arpp.toml"

            def write(model, at):
                f.write_text(f'[fixtures]\ndev = ["x"]\n[[agents]]\nname = "a"\nrole = "researcher"\nruntime = "claude-once"\nmodel = "{model}"\n')
                os.utime(f, (at, at))
            with mock.patch.object(paths, "CONFIG", f), mock.patch.object(config, "CONFIG", f):
                write("one", 1000)
                cfg = config.load_config()
                data = tui.Data(cfg)
                write("two", 2000)
                data.reload_cfg()
                self.assertEqual(model_of(cfg, "a"), "two")
                f.write_text("[[agents")                       # broken: the last good settings stay
                data.reload_cfg()
                self.assertEqual(model_of(cfg, "a"), "two")

    def test_opencode_agents_use_is_counted(self):
        import json, sqlite3, tempfile, time
        from unittest import mock
        from arpp.core import runners
        with tempfile.TemporaryDirectory() as d, mock.patch.object(runners, "HOME", Path(d)):
            (Path(d) / "opencode/data/opencode").mkdir(parents=True)
            db = sqlite3.connect(Path(d) / "opencode/data/opencode/opencode.db")
            db.execute("create table message (time_created integer, data text)")
            for provider, at, n in (("uni", time.time(), 70), ("uni", time.time() - 9 * 86400, 30), ("else", time.time(), 5)):
                db.execute("insert into message values (?, ?)", (int(at * 1000), json.dumps({"providerID": provider, "tokens": {
                    "input": n, "output": 1, "reasoning": 0, "cache": {"read": 0, "write": 0}}})))
            db.execute("insert into message values (1, ?)", (json.dumps({"role": "user"}),))
            db.commit()
            db.close()
            self.assertEqual(runners.ask_opencode("uni")["tokens"], {"total": 102, "today": 71, "requests": 1})

    def test_one_command_for_ideas(self):
        from arpp.core import tui
        for kind, unit in (("research", "idea"), ("tasks", "task")):
            c = object.__new__(tui.Console)
            c.cfg, c.level, c.team = {"project": {"kind": kind}, "agents": []}, None, lambda: []
            c.may = lambda command: True
            names = [x[0] for x in c.bar_commands()]
            self.assertIn(unit + "s", names)
            self.assertNotIn(unit, names)                 # adding one happens in the list
            self.assertEqual(sorted(m[0].split(" [")[0].split(" <")[0] for m in c.bar_matches("")), sorted(names))

    def test_search_by_name_finds_exactly_that_name(self):
        from arpp.core.search import mentions
        docs = [{"ts": str(k), "fields": {"text": t}} for k, t in enumerate(
            ("scored_0283 then scored_0398", "scored_0520: 0 saved", "0520 again, mixes tried", "10520 steps"))]
        self.assertEqual([d["ts"] for d in mentions(docs, "scored_0520")], ["2", "1"])
        self.assertEqual(mentions(docs, "shared helpers"), [])

    def test_the_ledger_shows_notes_when_there_are_no_experiments(self):
        from unittest import mock
        from arpp.core import tui
        c = object.__new__(tui.Console)
        c.data = mock.Mock(s={"ideas": {1: {"ts": "3", "agent": "b", "text": "fewer helpers", "why": "", "n": 1}}, "messages": [
            {"kind": "msg", "ts": "1", "agent": "a", "text": "scored_0520 tried", "note": True},
            {"kind": "msg", "ts": "2", "agent": "a", "to": "b", "text": "yours"}, {"kind": "review", "ts": "4", "agent": "a", "text": "x"}]})
        self.assertEqual([r[2] for r in c.note_rows()], ["idea", "b", "note"])
        self.assertEqual(len(c.note_rows("0520")), 1)

    def test_a_login_that_is_off_is_never_picked(self):
        import argparse, contextlib, io, tempfile
        from unittest import mock
        from arpp.core import runners
        cfg = {"runtimes": {"c": "claude -p {prompt_q}", "x": "codex exec {prompt_q}"}, "usage": {"switch_at": 90},
               "agents": [{"name": "a", "runtime": "c", "account": "second", "fallback": [{"runtime": "c", "account": "first"}, "x"]}]}

        def pick():
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                runners.cmd_pick(argparse.Namespace(agent="a"), cfg)
            return out.getvalue().strip(), runners.as_next(cfg, "a")["agents"][0].get("account")
        full = {"claude-second"}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(runners, "STATE", Path(d)), \
                mock.patch.object(runners, "HOME", Path(d)), mock.patch.object(runners, "logged_in", lambda *a: True), \
                mock.patch.object(runners, "used_up", lambda t, a, *x, **k: 9e9 if runners.key(t, a) in full else None):
            self.assertEqual(pick(), ("1", "first"))           # the second is used up: the first stands in
            runners.turn_off({"claude-first"})
            self.assertEqual(pick(), ("2", ""))                # off: straight to codex
            full.clear()
            self.assertEqual(pick(), ("0", "second"))
            runners.turn_off({"claude-second"})
            self.assertEqual(pick(), ("1", "first"))
            self.assertFalse(runners.switched_off(cfg, "a"))
            runners.turn_off({"claude-first", "claude-second", "codex"})
            self.assertTrue(runners.switched_off(cfg, "a"))    # the console says so instead of "waiting for work"
            from arpp.core import tui
            c = object.__new__(tui.Console)
            c.cfg, c.data = cfg, mock.Mock(s={"stalled": {}, "experiments": {}})
            c.caps = lambda name: set()
            with mock.patch.object(tui, "idle_since", lambda name: 1.0):
                self.assertIn("requested model unavailable", c.team_status("a", True, False)[0])
                runners.turn_off(set())
                self.assertIn("waiting for work", c.team_status("a", True, False)[0])


class DialogFlows(unittest.TestCase):
    # Functions that open more than one dialog but don't need steps(), and why.
    NOT_A_FLOW = {
        "folder": "a browser: each choice opens the next folder; Esc closes it",
        "many_agents": "start or stop, then that list; Esc there cancels",
        "accounts_view": "a list that shows itself again after each dialog",
        "tasks_view": "a list that shows itself again after each dialog",
        "pick_model": "typing an id: Esc returns to the list (it asks again)",
        "choose_auth": "a loop: Esc on the key comes back to this choice",
        "loop": "the project list: each key opens one flow, then the list comes back",
        "area": "a step of add_task: a new area's name falls back to the list",
        "docs": "a step of new_project: writing a new file returns to the list",
    }
    DIALOGS = {"text", "choose", "confirm", "folder", "files", "editor", "table"}

    def test_every_flow_of_dialogs_goes_back_one_step_on_esc(self):
        import ast
        tree = ast.parse((REPO / "arpp" / "core" / "tui.py").read_text())
        bad = []
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef) or fn.name in self.NOT_A_FLOW:
                continue
            own = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                   and n.func.attr in self.DIALOGS and not isinstance(n.func.value, ast.Name)
                   or isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in self.DIALOGS
                   and isinstance(n.func.value, ast.Name) and n.func.value.id in ("d", "self")]
            inner = {id(n) for sub in ast.walk(fn) if isinstance(sub, ast.FunctionDef) and sub is not fn
                     for n in ast.walk(sub)}
            own = [n for n in own if id(n) not in inner]           # dialogs inside steps count for those steps
            uses_steps = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "steps"
                             for n in ast.walk(fn))
            if len(own) >= 2 and not uses_steps:
                bad.append(f"{fn.name} (line {fn.lineno})")
        self.assertEqual(bad, [], "these open several dialogs in a row: run them through steps() so Esc goes "
                                  "back one, or add them to NOT_A_FLOW with the reason")


class OnePlace(unittest.TestCase):
    """What the console shows and what it does come from one definition, so that they can't drift apart."""

    def setUp(self):
        import ast
        self.ast, self.src = ast, (REPO / "arpp" / "core" / "tui.py").read_text()
        self.classes = {c.name: {f.name: f for f in c.body if isinstance(f, ast.FunctionDef)}
                        for c in ast.parse(self.src).body if isinstance(c, ast.ClassDef)}

    def letters(self, fn):
        return {n.value for n in self.ast.walk(fn) if isinstance(n, self.ast.Constant) and isinstance(n.value, str)
                and len(n.value) == 1 and n.value.isalpha()}

    def test_keys_are_defined_only_in_the_table(self):
        console, picker = self.classes["Console"], self.classes["Picker"]
        self.assertEqual(self.letters(console["_next_step"]) - set("nsxmlt"), set())
        for call in (n for n in self.ast.walk(console["_next_step"]) if isinstance(n, self.ast.Tuple)):
            first = [e.value for e in call.elts if isinstance(e, self.ast.Constant) and isinstance(e.value, str) and len(e.value) == 1 and e.value.isalpha()]
            self.assertIn(first, ([], ["n"]), "the top box takes its key from keys(): use self.shown()")
        self.assertEqual(self.letters(console["key"]), {"L", "l"}, "add the key to Console.keys()")
        self.assertEqual(self.letters(picker["loop"]), set(), "add the key to Picker.keys()")

    def test_the_top_box_offers_what_the_bottom_line_offers(self):
        from types import SimpleNamespace as NS
        from arpp.core import tui
        for up, want in (((), ("m", "start multiple agents")), (("a", "b", "c"), ("m", "stop multiple agents")), (("a",), ("m", "start multiple agents"))):
            c = object.__new__(tui.Console)
            c.level, c.data = None, NS(windows={tui.agent_window(n) for n in up}, agents_up=bool(up))
            c.team, c.selected = lambda: ["a", "b", "c"], lambda: (None, None)
            key, words, action = c.shown("m", "s", words="start")
            self.assertEqual((key, words), want)
            self.assertEqual(action, c.keys()[key][2])               # the box does what the key does
        c.team = lambda: ["a"]                                       # one agent: not "multiple"
        self.assertEqual(c.shown("m", "x", words="stop")[:2], ("x", "stop"))

    def test_only_one_way_to_leave_the_screen(self):
        self.assertEqual(self.src.count("def_prog_mode"), 1, "use outside()")


class Takeover(unittest.TestCase):
    """/takeover: the order of logins an agent uses, as it is changed and written back"""
    CFG = {"runtimes": {"claude-once": "claude -p {prompt_q}", "codex-once": "codex exec {prompt_q}", "claude": "claude {prompt_q}",
                        "or-once": "codex exec -c model_provider=arpp_openrouter {prompt_q}"}, "usage": {"switch_at": 95},
           "agents": [{"name": "a", "runtime": "claude-once", "account": "second", "model": "sonnet", "fallback": [
                           {"runtime": "claude-once", "account": "first", "model": "sonnet"}, "codex-once"]},
                      {"name": "b", "runtime": "claude-once", "account": "first", "model": "opus"},
                      {"name": "c", "runtime": "claude"}, {"name": "d", "runtime": "or-once"}]}

    def setUp(self):
        from arpp.core import takeover
        self.t = takeover

    def test_an_order_survives_being_written_back(self):
        a = self.CFG["agents"][0]
        self.assertEqual(self.t.fields(self.t.order(self.CFG, "a")), {k: a[k] for k in ("runtime", "account", "model", "fallback")})
        self.assertEqual(self.t.fields(self.t.order(self.CFG, "b"))["fallback"], [])

    def test_copying_keeps_the_first_login_and_the_models(self):
        got = self.t.copied(self.CFG, self.t.order(self.CFG, "a"), "b")
        self.assertEqual([(c["runtime"], c["account"], c["model"]) for c in got],
                         [("claude-once", "first", "opus"), ("claude-once", "second", "opus"), ("codex-once", "", "")])

    def test_who_can_be_replaced(self):
        self.assertEqual([bool(self.t.why_fixed(self.CFG, n)) for n in "abcd"], [False, False, True, True])


if __name__ == "__main__":
    unittest.main()


class Progress(unittest.TestCase):
    CFG = {"project": {"kind": "research"}, "metric": {"direction": "minimize"}, "lead": "lead"}

    def test_bar_cells(self):
        from arpp.core.progress import cells
        n = {"accepted": 0, "approved": 1, "passed": 1, "in progress": 60, "closed": 2}
        got = dict(cells(n, 24))
        self.assertEqual(sum(got.values()), 24)
        self.assertNotIn("accepted", got)                       # nothing there: no cell
        self.assertTrue(all(v >= 1 for v in got.values()))      # whatever exists is visible
        self.assertEqual(cells({"accepted": 0}, 24), [])

    def test_approved_work_shows_before_it_is_accepted(self):
        from unittest import mock
        from arpp.core import progress
        ev = {"kind": "eval_done", "exp": "x", "rev": 1, "base": "v0", "base_scores": {"a": 200.0}, "scores": {"a": 190.0}}
        e = {"id": "x", "agent": "bob", "status": "handed-off", "class": "good", "evals": [ev], "reviews": []}
        s = {"experiments": {"x": e}, "ideas": {}, "accepted": "v0"}
        with mock.patch.object(progress, "review_state", lambda c, s, e, r: (["rita"], [])):
            self.assertEqual(progress.counts(self.CFG, s)["approved"], 1)
            got = progress.score(self.CFG, s, [ev])
            self.assertEqual((got["series"], got["waiting"]), ([("v0", 200.0)], ("x", 190.0, 0.05)))
        with mock.patch.object(progress, "review_state", lambda c, s, e, r: (["rita"], ["carl"])):
            self.assertEqual(progress.stage(self.CFG, s, e), "in progress")        # somebody asked for changes
        e["status"] = "accepted"
        got = progress.score(self.CFG, s, [ev, {"kind": "accept", "exp": "x", "version": "v1"},
                                           {"kind": "rollback", "version": "v0"}])
        self.assertEqual([v for v, _ in got["series"]], ["v0", "v1", "v0"])
        self.assertEqual((got["gain"], got["waiting"]), (0.0, None))


    def test_last_improvement(self):
        from arpp.core.progress import ago, last_step
        s = {"accepted": "v1", "versions": {"v0": {"id": "v0", "exp": None, "ts": "x"},
                                            "v1": {"id": "v1", "exp": "x", "ts": "2026-01-01T00:00:00+00:00"}},
             "experiments": {"x": {"agent": "bob"}}}
        got = last_step(s, [{"kind": "accept", "version": "v1", "dev_improvement": 0.02}])
        self.assertEqual((got["agent"], got["gain"]), ("bob", 0.02))
        at = datetime.fromisoformat(got["ts"]).timestamp()
        self.assertEqual([ago(got["ts"], at + x) for x in (5, 720, 7500, 90000, 200000)],
                         ["just now", "12 min ago", "2 h 05 min ago", "1 day ago", "2 days ago"])
        self.assertIsNone(last_step({**s, "accepted": "v0"}, []))       # rolled back to the start


class Runners(unittest.TestCase):
    CFG = {"runtimes": {"claude-once": "claude -p {prompt_q}", "codex-once": "codex exec {prompt_q}"},
           "usage": {"switch_at": 95}, "agents": [{"name": "alice", "runtime": "claude-once", "fallback": [
               {"runtime": "claude-once", "account": "second"}, "codex-once"]}]}

    def setUp(self):
        import tempfile
        from unittest import mock
        from arpp.core import runners
        self.r, self.dir = runners, Path(tempfile.mkdtemp())
        for name, value in (("HOME", self.dir), ("STATE", self.dir), ("ask", lambda *a: None),
                            ("logged_in", lambda t, a: True)):
            p = mock.patch.object(runners, name, value)
            p.start()
            self.addCleanup(p.stop)

    def pick(self):
        import argparse, contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.r.cmd_pick(argparse.Namespace(agent="alice"), self.CFG)
        return out.getvalue().strip()

    def test_readings(self):
        got = self.r.parse_claude("Current session: 80% used · resets Dec 31 at 5:50pm (Europe/Berlin)\n"
                                  "Current week (all models): 22% used · day 3 of 7 · resets Jan 5, 2027 at 8am (Europe/Berlin)")
        self.assertEqual(got["week"], (22.0, 1799132400.0))
        self.assertEqual(got["short"][0], 80.0)
        self.assertEqual(self.r.parse_claude("something else"), {})
        for said, hit in (("You've hit your limit · resets 5pm", True), ("Weekly limit reached", True),
                          ("The 48 register limit decides which values a search may use", False)):
            self.assertEqual(bool(self.r.LIMIT.search(said)), hit, said)

    def test_the_next_choice_takes_over_and_gives_back(self):
        soon = time.time() + 3600
        self.assertEqual(self.pick(), "0")                                       # no reading: its own runtime
        self.r.save("claude", {"short": (97, soon), "at": time.time()})
        self.assertEqual(self.pick(), "1")                                       # the second account
        self.r.save("claude-second-limit", {"until": soon})                      # it said "limit" itself
        self.assertEqual(self.pick(), "2")
        self.assertEqual(self.r.label(self.CFG, self.r.running(self.CFG, "alice")[1]), "codex")
        self.r.save("claude", {"short": (97, time.time() - 5), "at": time.time()})   # its window has reset
        self.assertEqual(self.pick(), "0")

    def test_who_may_use_an_account(self):
        import tomllib
        cfg = {"runtimes": {**self.CFG["runtimes"]}, "agents": [
            {"name": "a", "runtime": "claude-once", "model": "opus", "fallback": ["codex-once"]},
            {"name": "b", "runtime": "codex-once"}]}
        new = {"runtime": "claude-once", "account": "two"}
        got = self.r.fallbacks(cfg, "a", "claude", "two", True)
        self.assertEqual(got, [{**new, "model": "opus"}, "codex-once"])          # its own CLI first
        self.assertEqual(self.r.fallbacks(cfg, "b", "claude", "two", True), [new])
        self.assertEqual(tomllib.loads("x = " + self.r.toml_value(got))["x"], got)
        cfg["agents"][0]["fallback"] = got
        self.assertEqual(self.r.fallbacks(cfg, "a", "claude", "two", True), got)     # not twice
        self.assertEqual(self.r.fallbacks(cfg, "a", "claude", "two", False), ["codex-once"])
        (self.dir / "accounts" / "claude-two").mkdir(parents=True)
        self.assertEqual(self.r.accounts(), [("claude", "two")])

    def test_a_list_changed_after_the_start_doesnt_shift_the_loop(self):
        import json
        from unittest import mock
        new = {**self.CFG, "agents": [{**self.CFG["agents"][0], "fallback": [
            {"runtime": "claude-once", "account": "first"}, *self.CFG["agents"][0]["fallback"]]}]}
        soon = time.time() + 3600
        for k in ("claude", "claude-second"):
            self.r.save(k, {"short": (97, soon), "at": time.time()})
        with mock.patch.dict(os.environ, {"ARPP_RUNS": json.dumps(self.r.choices(self.CFG, "alice"))}):
            self.assertEqual(self.pick(), "2")                                   # still codex, as its window knows it
        self.assertEqual(self.r.label(new, self.r.running(new, "alice")[1]), "codex")

    def test_agents_can_stay_off_the_humans_login(self):
        new = self.r.off_shared(self.CFG, "alice", "claude")
        self.assertEqual(new, {"account": "second", "fallback": ["codex-once"]})
        moved = {**self.CFG, "agents": [{**self.CFG["agents"][0], **new}]}
        self.assertIsNone(self.r.off_shared(moved, "alice", "claude"))
        self.assertIsNone(self.r.off_shared(moved, "alice", "codex"))        # no second login of it: left alone

    def test_an_account_without_a_login_is_skipped(self):
        from unittest import mock
        self.r.save("claude", {"short": (97, time.time() + 3600), "at": time.time()})
        with mock.patch.object(self.r, "logged_in", lambda t, a: not a):
            self.assertEqual(self.pick(), "2")
        self.assertFalse((self.dir / "accounts").exists())                       # looking creates nothing

    def test_the_loop_runs_what_was_picked(self):
        import subprocess
        case = self.r.loop_case(["echo own", "echo second", "echo third"])
        for run, said in (("0", "own"), ("1", "second"), ("2", "third"), ("", "own"), ("junk", "own")):
            self.assertEqual(subprocess.run(["sh", "-c", f"run={run}; {case}"], capture_output=True, text=True).stdout.strip(), said)


class Dancers(unittest.TestCase):
    def test_layout_by_crew(self):
        from arpp.core import dancer
        self.assertEqual(dancer.area(["claude"], 100, 20), (dancer.WIDTH, "solo"))
        self.assertEqual(dancer.area(["claude", "codex", "gemini"], 100, 20), (45, "line"))
        self.assertEqual(dancer.area(["claude"] * 6, 100, 20)[1], "club")
        self.assertIsNone(dancer.area(["claude"], 10, 20))

    def test_club_draws_within_its_area(self):
        from unittest import mock
        from arpp.core import dancer
        cells = []
        with mock.patch.object(dancer, "pair", lambda *a, **k: 0):
            dancer._club(lambda y, x, s, a=0: cells.append((y, x, s)), 0, 0, 40,
                         ["claude", "codex", "gemini", None, "claude", "codex"], 10.2, 60, 0)
        self.assertTrue(cells)
        self.assertTrue(all(0 <= y < dancer.HEIGHT and 0 <= x and x + len(s) <= 40 for y, x, s in cells))


class Tokens(unittest.TestCase):
    def test_a_token_never_reads_as_an_option(self):
        from arpp.core.permissions import new_token
        self.assertFalse(any(new_token().startswith("-") for _ in range(2000)))
