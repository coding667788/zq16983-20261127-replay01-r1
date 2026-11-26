"""The JSON command line interface."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import fixtures as fx


class CliTests(unittest.TestCase):
    def test_check_passing_board(self):
        code, doc, _text = fx.run_cli(
            ["check", str(fx.case_path("case-b-clean.json")), "--adopt", "g-withdraw-c2"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(doc["command"], "check")
        self.assertTrue(doc["ok"])
        self.assertIsNone(doc["witness"])

    def test_check_failing_board_sets_exit_one(self):
        code, doc, _text = fx.run_cli(["check", str(fx.case_path("case-b-clean.json"))])
        self.assertEqual(code, 1)
        self.assertFalse(doc["ok"])
        self.assertIsNotNone(doc["witness"])
        self.assertEqual(doc["witness"]["kind"], "RESTART")

    def test_check_unknown_group_is_a_usage_error(self):
        code, doc, _text = fx.run_cli(
            ["check", str(fx.case_path("case-b-clean.json")), "--adopt", "nope"]
        )
        self.assertEqual(code, 2)
        self.assertEqual(doc["error"], "usage")

    def test_check_verbose_includes_log(self):
        code, doc, _text = fx.run_cli(
            ["check", str(fx.case_path("case-b-clean.json")), "-v", "--limit", "3"]
        )
        self.assertEqual(code, 1)
        self.assertIn("log", doc)
        self.assertLessEqual(len(doc["violations"]), 3)
        self.assertTrue(all("verdict" in e for e in doc["log"]))

    def test_solve_feasible(self):
        code, doc, _text = fx.run_cli(["solve", str(fx.case_path("case-b-clean.json"))])
        self.assertEqual(code, 0)
        self.assertTrue(doc["feasible"])
        self.assertEqual(doc["chosen"]["adopted"], ["g-withdraw-c2"])

    def test_solve_infeasible(self):
        code, doc, _text = fx.run_cli(["solve", str(fx.case_path("case-d-infeasible.json"))])
        self.assertEqual(code, 1)
        self.assertFalse(doc["feasible"])
        self.assertIsNone(doc["chosen"])

    def test_plan_includes_baseline_and_solution(self):
        code, doc, _text = fx.run_cli(["plan", str(fx.case_path("case-e-fork-reuse.json"))])
        self.assertEqual(code, 0)
        self.assertIn("baseline", doc)
        self.assertIn("solution", doc)
        self.assertEqual(doc["solution"]["chosen"]["adopted"], ["g-withdraw-c2"])

    def test_replay_one_schedule(self):
        code, doc, _text = fx.run_cli(
            [
                "replay",
                str(fx.case_path("case-b-clean.json")),
                "--adopt",
                "g-withdraw-c2",
                "--schedule",
                "s1",
            ]
        )
        self.assertEqual(code, 0)
        self.assertEqual(doc["schedule"], "s1")
        self.assertGreater(len(doc["log"]), 0)

    def test_replay_unknown_schedule(self):
        code, doc, _text = fx.run_cli(
            ["replay", str(fx.case_path("case-b-clean.json")), "--schedule", "nope"]
        )
        self.assertEqual(code, 2)
        self.assertEqual(doc["error"], "usage")

    def test_normalise(self):
        code, doc, _text = fx.run_cli(["normalise", str(fx.case_path("case-b-clean.json"))])
        self.assertEqual(code, 0)
        self.assertEqual(doc["command"], "normalise")
        self.assertEqual(doc["min_served"], 2)
        v2 = next(v for v in doc["versions"] if v["id"] == "v2")
        self.assertIn("core", v2["resolved"])

    def test_stdin_input(self):
        text = fx.case_path("case-f-image-only.json").read_text(encoding="utf-8")
        code, doc, _text = fx.run_cli(["check", "-"], stdin=text)
        self.assertEqual(code, 1)
        self.assertEqual(doc["case_id"], "case-f-image-only")

    def test_invalid_json_is_a_spec_error(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bad.json"
            path.write_text("{not json", encoding="utf-8")
            code, doc, _text = fx.run_cli(["check", str(path)])
        self.assertEqual(code, 2)
        self.assertEqual(doc["error"], "json")

    def test_spec_error_reports_the_path(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bad.json"
            doc = fx.base_board(domains=["only-one"])
            path.write_text(json.dumps(doc), encoding="utf-8")
            code, out, _text = fx.run_cli(["check", str(path)])
        self.assertEqual(code, 2)
        self.assertEqual(out["error"], "domains")
        self.assertEqual(out["path"], "$.domains")

    def test_verify_evidence_reproduces_the_witness(self):
        code, doc, _text = fx.run_cli(
            ["verify-evidence", str(fx.case_path("case-b-clean.json"))]
        )
        self.assertEqual(code, 0)
        self.assertTrue(doc["reproduced"])


class SubprocessTests(unittest.TestCase):
    """The launcher must work from any directory, with ``python -I``."""

    def test_launcher_runs_from_a_foreign_cwd(self):
        launcher = fx.ROOT / "tools" / "branchpublish_cli.py"
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.run(
                [sys.executable, "-I", str(launcher), "check",
                 str(fx.case_path("case-b-clean.json")), "--adopt", "g-withdraw-c2"],
                cwd=td,
                capture_output=True,
                text=True,
                timeout=180,
            )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr[-2000:])
        doc = json.loads(proc.stdout)
        self.assertTrue(doc["ok"])

    def test_launcher_is_immune_to_a_stray_json_module(self):
        launcher = fx.ROOT / "tools" / "branchpublish_cli.py"
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "json.py").write_text("raise SystemExit('planted')\n", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-I", str(launcher), "normalise",
                 str(fx.case_path("case-b-clean.json"))],
                cwd=td,
                capture_output=True,
                text=True,
                timeout=180,
            )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr[-2000:])
        self.assertEqual(json.loads(proc.stdout)["command"], "normalise")


if __name__ == "__main__":
    unittest.main()
