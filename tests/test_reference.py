"""Exhaustive all-path reference, cross-checked against the production checker.

The reference enumerates every interleaving by hand and derives the constraints
from scratch.  Small boards must agree with the engine on *both* directions:

* if the reference finds no violation of any constraint, the engine must also
  report ``ok`` and satisfy liveness;
* if the reference does find one, the engine must report a failure too, and the
  engine's witness constraint must be one the reference also found.
"""

from __future__ import annotations

import unittest

import fixtures as fx
from branchpublish.checker import Checker, liveness
from branchpublish.engine import Engine
from branchpublish.reference import CONSTRAINTS, Reference, minor_findings


def reference_all(board, adopted, max_paths=200_000):
    engine = Engine(board)
    ref = Reference(board, engine, max_paths=max_paths)
    for sched in board.schedules:
        ref.explore(sched.order, adopted)
    return ref, minor_findings(ref)


class ReferenceAgreementTests(unittest.TestCase):
    def _agree(self, name, adopted, depth=2):
        board = fx.load(name)
        engine = Engine(board)
        checker = Checker(board, engine)
        result = checker.check(adopted=adopted, recovery_depth=depth)
        live = liveness(board, engine, adopted)
        ref, findings = reference_all(board, adopted)
        return board, result, live, ref, findings

    def test_clean_board_passes_both(self):
        _b, result, live, ref, findings = self._agree(
            "case-b-clean.json", frozenset({"g-withdraw-c2"})
        )
        self.assertEqual(findings, [])
        self.assertTrue(result.ok)
        self.assertTrue(all(v["satisfied"] for v in live.values()))

    def test_broken_board_fails_both(self):
        _b, result, live, ref, findings = self._agree("case-b-clean.json", frozenset())
        self.assertTrue(findings)
        self.assertFalse(result.ok)
        discovered = {f.constraint for f in findings}
        self.assertIn(result.witness.constraint, discovered)

    def test_infeasible_board_fails_both_under_any_subset(self):
        board = fx.load("case-d-infeasible.json")
        for adopted in (frozenset(), frozenset({"g-publish-c2"})):
            engine = Engine(board)
            result = Checker(board, engine).check(adopted=adopted)
            ref, findings = reference_all(board, adopted)
            self.assertTrue(findings, msg=f"reference saw no violation with {sorted(adopted)}")
            self.assertFalse(result.ok)
            self.assertIn(result.witness.constraint, {f.constraint for f in findings})

    def test_retention_failure_appears_in_both(self):
        _b, result, _live, ref, findings = self._agree(
            "case-d-infeasible.json", frozenset({"g-publish-c2"})
        )
        self.assertIn("rollback", {f.constraint for f in findings})
        self.assertEqual(result.witness.constraint, "rollback")

    def test_reference_reports_a_short_path_for_every_constraint(self):
        _b, _result, _live, ref, findings = self._agree("case-a-staging-overwrite.json", frozenset())
        by_constraint = {f.constraint: f for f in findings}
        self.assertTrue(by_constraint)
        for name, f in by_constraint.items():
            self.assertIn(name, CONSTRAINTS)
            self.assertGreater(f.steps, 0)

    def test_reference_bounds_paths(self):
        board = fx.load("case-a-staging-overwrite.json")
        engine = Engine(board)
        ref = Reference(board, engine, max_paths=10)
        with self.assertRaises(RuntimeError):
            for sched in board.schedules:
                ref.explore(sched.order, frozenset())


if __name__ == "__main__":
    unittest.main()

