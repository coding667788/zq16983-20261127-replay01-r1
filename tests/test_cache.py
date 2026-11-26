"""Equivalence caching: equivalent states must be derived at most once."""

from __future__ import annotations

import unittest

import fixtures as fx
from branchpublish.checker import Checker
from branchpublish.engine import Engine
from branchpublish.state import Image


class ServingCacheTests(unittest.TestCase):
    def setUp(self):
        self.board = fx.load("case-b-clean.json")
        self.engine = Engine(self.board)

    def test_identical_queries_hit_the_cache(self):
        image = self.engine.initial_state().image
        first = self.engine.serving(image, "v0", frozenset())
        misses = self.engine.stats["serving_misses"]
        second = self.engine.serving(image, "v0", frozenset())
        self.assertEqual(first, second)
        self.assertEqual(self.engine.stats["serving_misses"], misses)
        self.assertEqual(self.engine.stats["serving_hits"], 1)

    def test_structurally_equal_images_share_the_cache(self):
        image = self.engine.initial_state().image
        rebuilt = Image(
            data=image.data,
            durable=image.durable,
            manifests=image.manifests,
            pointer=image.pointer,
            withdrawn=image.withdrawn,
            revoked=image.revoked,
            released=image.released,
            commits=image.commits,
            receipts=image.receipts,
        )
        self.engine.serving(image, "v0", frozenset())
        misses = self.engine.stats["serving_misses"]
        self.engine.serving(rebuilt, "v0", frozenset())
        self.assertEqual(self.engine.stats["serving_misses"], misses)

    def test_down_sets_are_part_of_the_key(self):
        image = self.engine.initial_state().image
        self.engine.serving(image, "v0", frozenset())
        misses = self.engine.stats["serving_misses"]
        self.engine.serving(image, "v0", frozenset({"d1"}))
        self.assertEqual(self.engine.stats["serving_misses"], misses + 1)

    def test_recovery_is_memoised(self):
        state = self.engine.initial_state()
        image = self.engine._publish(state, self.board.candidates["c1"])[-1].image
        self.engine.recover(image, frozenset())
        misses = self.engine.stats["recover_misses"]
        self.engine.recover(image, frozenset())
        self.assertEqual(self.engine.stats["recover_misses"], misses)


class OptimiserCacheTests(unittest.TestCase):
    def test_subset_assessment_is_cached(self):
        board = fx.load("case-e-fork-reuse.json")
        from branchpublish.opt import Optimiser

        opt = Optimiser(board, Engine(board))
        opt.solve(early_stop=False)          # force the full lattice
        size = len(opt._cache)
        self.assertEqual(size, 2 ** len(board.groups))
        # re-assessment must not grow the cache
        for gid in board.groups:
            opt.assess(frozenset({gid}))
        self.assertEqual(len(opt._cache), size)


class CheckerDeterminismTests(unittest.TestCase):
    def test_two_fresh_engines_agree(self):
        board = fx.load("case-e-fork-reuse.json")
        a = Checker(board, Engine(board)).check(adopted=frozenset({"g-withdraw-c2"}))
        b = Checker(board, Engine(board)).check(adopted=frozenset({"g-withdraw-c2"}))
        self.assertEqual(a.observations, b.observations)
        self.assertEqual([v.to_json() for v in a.violations], [v.to_json() for v in b.violations])

    def test_observation_count_is_stable(self):
        board = fx.load("case-b-clean.json")
        engine = Engine(board)
        a = Checker(board, engine).check(adopted=frozenset({"g-withdraw-c2"}))
        b = Checker(board, engine).check(adopted=frozenset({"g-withdraw-c2"}))
        self.assertEqual(a.observations, b.observations)


if __name__ == "__main__":
    unittest.main()
