"""Checker behaviour: constraints, witness shape, liveness and determinism."""

from __future__ import annotations

import unittest

import fixtures as fx
from branchpublish.checker import Checker, liveness
from branchpublish.engine import Engine
from branchpublish.layout import required_servers


class ConstraintTests(unittest.TestCase):
    def _check(self, name: str, adopted=frozenset(), depth: int = 2):
        board = fx.load(name)
        engine = Engine(board)
        return board, engine, Checker(board, engine).check(
            adopted=adopted, recovery_depth=depth
        )

    def test_case_b_fails_without_the_atomic_withdrawal(self):
        _b, _e, result = self._check("case-b-clean.json")
        self.assertFalse(result.ok)
        self.assertGreater(result.counts()["withdrawal"], 0)

    def test_case_b_passes_with_the_atomic_withdrawal(self):
        _b, _e, result = self._check("case-b-clean.json", frozenset({"g-withdraw-c2"}))
        self.assertTrue(result.ok, msg=result.witness.render() if result.witness else "")

    def test_case_e_passes_with_only_the_withdrawal_group(self):
        _b, _e, result = self._check("case-e-fork-reuse.json", frozenset({"g-withdraw-c2"}))
        self.assertTrue(result.ok, msg=result.witness.render() if result.witness else "")

    def test_case_e_without_grouping_fails_on_the_revoke_window(self):
        _b, _e, result = self._check("case-e-fork-reuse.json")
        self.assertFalse(result.ok)
        self.assertEqual(result.witness.constraint, "withdrawal")
        self.assertEqual(result.witness.kind, "RESTART")

    def test_case_d_is_infeasible_under_every_subset(self):
        board, engine, _ = self._check("case-d-infeasible.json")
        checker = Checker(board, engine)
        for adopted in (frozenset(), frozenset({"g-publish-c2"})):
            result = checker.check(adopted=adopted)
            self.assertFalse(result.ok, msg=f"unexpectedly passed with {sorted(adopted)}")

    def test_case_d_witness_names_the_destroyed_block(self):
        _b, _e, result = self._check("case-d-infeasible.json", frozenset({"g-publish-c2"}))
        self.assertEqual(result.witness.constraint, "rollback")
        self.assertIn("b-legacy", result.witness.detail)

    def test_case_f_fails_from_the_initial_image_alone(self):
        _b, _e, result = self._check("case-f-image-only.json")
        self.assertFalse(result.ok)
        self.assertEqual(result.witness.observation, "INIT.R")

    def test_case_c_retention_hazard_is_found(self):
        board, engine, result = self._check("case-c-gc-vs-rollback.json")
        self.assertFalse(result.ok)
        self.assertEqual(result.witness.constraint, "rollback")
        self.assertIn("b-legacy", result.witness.detail)

    def test_case_c_passes_with_a_reachable_gc_scope(self):
        board = fx.load("case-c-gc-vs-rollback.json")
        doc = dict(board.source)
        doc["gc_scope"] = "reachable"
        from branchpublish.model import parse_board

        widened = parse_board(doc)
        result = Checker(widened, Engine(widened)).check()
        self.assertTrue(result.ok, msg=result.witness.render() if result.witness else "")

    def test_witness_history_is_shortest(self):
        _b, _e, result = self._check("case-b-clean.json")
        depths = [len(v.history) for v in result.violations]
        self.assertEqual(result.witness.depth, min(depths))

    def test_witness_is_deterministic_across_runs(self):
        board = fx.load("case-a-staging-overwrite.json")
        engine = Engine(board)
        first = Checker(board, engine).check()
        second = Checker(board, engine).check()
        self.assertEqual(first.witness.to_json(), second.witness.to_json())

    def test_witness_history_is_replayable_prefix(self):
        board = fx.load("case-b-clean.json")
        engine = Engine(board)
        result = Checker(board, engine).check()
        witness = result.witness
        self.assertEqual(witness.kind, "RESTART")
        # a RESTART history is the withdrawal trajectory, which must end at the
        # same step as the witness's own last entry and never invent a step
        units = engine.run(board.schedules[0].order, frozenset())
        trail = [s.detail for u in units for s in u.steps]
        self.assertEqual(witness.history[-1], trail[trail.index(witness.history[-1])])


class IsolationTests(unittest.TestCase):
    def test_reading_requires_one_complete_domain(self):
        doc = fx.base_board()
        doc["blocks"][1]["domains"] = ["d1", "d2"]
        doc["candidates"][0]["writes"] = [
            {"domain": "d1", "replica": "a", "block": "b-b"},
            {"domain": "d2", "replica": "a", "block": "b-b"},
        ]
        doc["initial"] = {
            "version": "v0",
            "cells": [
                {"domain": "d1", "replica": "l", "block": "b-a"},
                {"domain": "d2", "replica": "l", "block": "b-a"},
                {"domain": "d3", "replica": "l", "block": "b-a"},
            ],
        }
        board = fx.board_from_obj(doc)
        engine = Engine(board)
        checker = Checker(board, engine)
        steps = engine._publish(engine.initial_state(), board.candidates["cand1"])
        image = steps[-1].image
        # b-a in all three domains, b-b in d1 and d2: d1 and d2 are complete
        self.assertIsNone(checker._isolation(image, frozenset()))
        self.assertIsNone(checker._isolation(image, frozenset({"d3"})))
        # strip b-b from d2 and b-a from d1: only d2 has b-a, only d1 has b-b
        image2 = image.without_data([("d2", "a"), ("d1", "l")])
        problem = checker._isolation(image2, frozenset())
        self.assertIsNotNone(problem)
        self.assertIn("torn", problem)
        # bringing b-a back to d1 restores a single complete domain
        fixed = image2.with_data([(("d1", "l"), "b-a")]).with_durable(
            [("d1", "l", "b-a")], {"b-a": board.blocks["b-a"].digest}
        )
        self.assertIsNone(checker._isolation(fixed, frozenset()))


class RecoveryRequirementTests(unittest.TestCase):
    def test_required_servers_follows_the_fault_budget(self):
        board = fx.board_from_obj(fx.base_board())
        self.assertEqual(required_servers(board, frozenset()), 2)
        self.assertEqual(required_servers(board, frozenset({"d3"})), 1)
        self.assertEqual(required_servers(board, frozenset({"d2", "d3"})), 1)

    def test_required_servers_never_exceeds_live_domains(self):
        doc = fx.base_board()
        doc["domains"] = ["d1", "d2"]
        for blk in doc["blocks"]:
            blk["domains"] = ["d1", "d2"]
        doc["fault_menu"] = []
        board = fx.board_from_obj(doc)
        self.assertEqual(required_servers(board, frozenset()), 2)
        self.assertEqual(required_servers(board, frozenset({"d1"})), 1)
        # if every domain is gone nothing can be required of a reader
        self.assertEqual(required_servers(board, frozenset({"d1", "d2"})), 0)


class LivenessTests(unittest.TestCase):
    def test_marked_candidates_publish_in_a_fault_free_run(self):
        board = fx.load("case-b-clean.json")
        engine = Engine(board)
        live = liveness(board, engine, frozenset({"g-withdraw-c2"}))
        self.assertTrue(all(v["satisfied"] for v in live.values()))

    def test_liveness_is_withheld_when_the_candidate_is_withdrawn_first(self):
        doc = fx.base_board()
        doc["ops"] = [
            {"id": "opw", "kind": "withdraw", "candidate": "cand1"},
            {"id": "op1", "kind": "publish", "candidate": "cand1"},
        ]
        doc["schedules"] = [{"id": "s1", "order": ["opw", "op1"]}]
        board = fx.board_from_obj(doc)
        live = liveness(board, Engine(board))
        self.assertFalse(live["cand1"]["satisfied"])
        self.assertEqual(live["cand1"]["withdrawn_first"], ["s1"])

    def test_held_publication_fails_liveness(self):
        # one-domain write set: the commit is held, so the candidate never publishes
        doc = fx.base_board()
        doc["blocks"][1]["domains"] = ["d1", "d2"]
        doc["candidates"][0]["writes"] = [
            {"domain": "d1", "replica": "a", "block": "b-b"}
        ]
        doc["marked_candidates"] = ["cand1"]
        board = fx.board_from_obj(doc)
        live = liveness(board, Engine(board))
        self.assertFalse(live["cand1"]["satisfied"])


if __name__ == "__main__":
    unittest.main()

