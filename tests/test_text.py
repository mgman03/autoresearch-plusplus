"""Unit tests for splitting run-together words (arpp/text.py).

Run: python3 tests/run.py (all modules in parallel) or python3 -m unittest discover tests
"""
import tempfile
import os
import re
import sys
import unittest
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from arpp.core import text  # noqa: E402

os.environ.setdefault("ARPP_HOME", tempfile.mkdtemp(prefix="arpp-home-"))   # never the real ~/.arpp


class Tidy(unittest.TestCase):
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


class Models(unittest.TestCase):
    def test_ids_and_choices_follow_the_actual_model(self):
        from arpp.core import models
        self.assertEqual(models.model_id("claude", "Claude Opus 5.5"), "claude-opus-5-5")
        self.assertEqual(models.model_id("codex", "GPT-6.1 Sol"), "gpt-6.1-sol")
        picks = models.choices("codex")
        self.assertTrue(picks and all(n.startswith("GPT") for _, n, _ in picks))
        self.assertEqual([v for *_, v in picks], sorted((v for *_, v in picks), reverse=True))
        cfg = {"agents": [{"name": "a", "runtime": "c", "model": "sonnet"}], "runtimes": {"c": "claude {prompt_q}"},
               "models": {}}
        self.assertEqual(models.model_of(cfg, "a"), "claude-sonnet-5-5")
        self.assertEqual(models.score(cfg, models.model_of(cfg, "a"))[1], "Claude Sonnet 5.5")


class DialogFlows(unittest.TestCase):
    # Functions that open more than one dialog but don't need steps(), and why.
    NOT_A_FLOW = {
        "folder": "a browser: each choice opens the next folder; Esc closes it",
        "toggle_mode": "one confirm or the other, never both",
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


if __name__ == "__main__":
    unittest.main()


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
