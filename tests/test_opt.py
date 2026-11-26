"""Optimiser: minimality, feasibility, caching and refusals."""

from __future__ import annotations

import unittest

import fixtures as fx
from branchpublish.engine import Engine
from branchpublish.opt import Optimiser


class OptimiserTests(unittest.TestCase):
    def _solve(self, name: str):
        board = fx.load(name)
        engine = Engine(board)
        opt = Optimiser(board, engine)
        return board, opt, opt.solve()

    def test_clean_case_chooses_the_withdrawal_group(self):
        _b, opt, doc = self._solve("case-b-clean.json")
        self.assertTrue(doc["feasible"])
        self.assertEqual(doc["chosen"]["adopted"], ["g-withdraw-c2"])
        self.assertEqual(doc["chosen"]["cost"], 3)

    def test_chosen_plan_is_actually_feasible(self):
        _b, opt, doc = self._solve("case-b-clean.json")
        adopted = frozenset(doc["chosen"]["adopted"])
        result, live = opt.assess(adopted)
        self.assertTrue(result.ok)
        self.assertTrue(all(v["satisfied"] for v in live.values()))

    def test_minimality_is_exhaustive_over_subsets(self):
        board, opt, doc = self._solve("case-e-fork-reuse.json")
        n = len(board.groups)
        # the whole lattice is the evidentiary universe; early stop may skip the
        # more expensive tail, but the reported universe proves the scope
        self.assertEqual(doc["universe"], 2 ** n)
        chosen_cost = doc["chosen"]["cost"]
        # no subset cheaper than chosen may be feasible
        from itertools import combinations

        ids = list(board.groups)
        cheaper_checked = 0
        for r in range(n + 1):
            for combo in combinations(ids, r):
                if opt.cost(frozenset(combo)) < chosen_cost:
                    cheaper_checked += 1
                    result, live = opt.assess(frozenset(combo))
                    ok = result.ok and all(v["satisfied"] for v in live.values())
                    self.assertFalse(ok, msg=f"cheaper feasible subset {combo}")
        self.assertGreater(cheaper_checked, 0)

    def test_full_lattice_confirms_minimality(self):
        board, opt, _doc = self._solve("case-e-fork-reuse.json")
        full = opt.solve(early_stop=False)
        self.assertTrue(full["feasible"])
        self.assertEqual(full["explored"], 2 ** len(board.groups))
        self.assertEqual(full["chosen"], opt.solve()["chosen"])

    def test_infeasible_case_reports_no_chosen_plan(self):
        _b, _opt, doc = self._solve("case-d-infeasible.json")
        self.assertFalse(doc["feasible"])
        self.assertIsNone(doc["chosen"])
        self.assertIn("closest", doc)

    def test_infeasible_case_never_relaxes_min_served(self):
        board, _opt, doc = self._solve("case-d-infeasible.json")
        # the closest plan must still report real violations, not a vacuous pass
        self.assertGreater(doc["closest"]["violations"], 0)
        self.assertEqual(board.min_served, 2)

    def test_tied_costs_break_deterministically(self):
        _b, opt, doc = self._solve("case-e-fork-reuse.json")
        again = opt.solve()
        self.assertEqual(doc["chosen"], again["chosen"])

    def test_assess_is_cached(self):
        _b, opt, _doc = self._solve("case-b-clean.json")
        entries = len(opt._cache)
        _r1, _l1 = opt.assess(frozenset())
        _r2, _l2 = opt.assess(frozenset())
        self.assertEqual(len(opt._cache), entries)

    def test_alternatives_are_listed_in_cost_order(self):
        _b, _opt, doc = self._solve("case-e-fork-reuse.json")
        costs = [doc["chosen"]["cost"]] + [a["cost"] for a in doc["alternatives"]]
        self.assertEqual(costs, sorted(costs))

    def test_all_groups_adopted_is_always_feasible_when_possible(self):
        board = fx.load("case-b-clean.json")
        opt = Optimiser(board, Engine(board))
        full = frozenset(board.groups)
        result, live = opt.assess(full)
        self.assertTrue(all(v["satisfied"] for v in live.values()))


if __name__ == "__main__":
    unittest.main()
