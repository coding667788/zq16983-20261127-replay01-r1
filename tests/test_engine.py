"""Simulator semantics: atomicity, crash images, recovery and retention."""

from __future__ import annotations

import unittest

import fixtures as fx
from branchpublish.engine import Engine, PH_POINTER, PH_REVOKE, PH_WRITE
from branchpublish.layout import retention_targets, valid_index


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.board = fx.board_from_obj(fx.base_board())
        self.engine = Engine(self.board)

    def test_initial_state_is_served(self):
        state = self.engine.initial_state()
        self.assertEqual(state.image.pointer, "v0")
        self.assertEqual(state.down, frozenset())
        served = self.engine.serving(state.image, "v0", frozenset())
        self.assertEqual(served, ("d1", "d2", "d3"))

    def test_publish_moves_pointer_only_after_writes_and_flush(self):
        state = self.engine.initial_state()
        steps = self.engine._publish(state, self.board.candidates["cand1"])
        phases = [s.phase for s in steps]
        self.assertEqual(phases[0], "begin")
        self.assertEqual(phases[-1], PH_POINTER)
        # every write and flush precedes the pointer replace
        pointer_at = phases.index(PH_POINTER)
        self.assertTrue(all(p in ("write", "flush", "begin", "verify") for p in phases[:pointer_at]))
        self.assertEqual(steps[-1].image.pointer, "v1")

    def test_commit_is_held_when_not_publishable(self):
        # only one domain in the write set -> cannot satisfy min_served
        doc = fx.base_board()
        doc["blocks"][1]["domains"] = ["d1", "d2"]
        doc["candidates"][0]["writes"] = [
            {"domain": "d1", "replica": "a", "block": "b-b"}
        ]
        board = fx.board_from_obj(doc)
        engine = Engine(board)
        state = engine.initial_state()
        steps = engine._publish(state, board.candidates["cand1"])
        self.assertEqual(steps[-1].phase, "held")
        self.assertEqual(steps[-1].image.pointer, "v0")

    def test_refused_when_claim_revoked(self):
        state = self.engine.initial_state()
        revoked = state.image.with_revoked(["c1"])
        steps = self.engine._publish(
            type(state)(revoked, state.down, state.done), self.board.candidates["cand1"]
        )
        self.assertEqual(steps[0].phase, "refused")
        self.assertEqual(steps[0].image.pointer, "v0")

    def test_atomic_group_collapses_interior_crash_image(self):
        doc = fx.base_board()
        doc["groups"] = [{"id": "g", "ops": ["op1", "op2"], "cost": 2}]
        board = fx.board_from_obj(doc)
        engine = Engine(board)
        units = engine.run(["op1", "op2"], frozenset({"g"}))
        self.assertEqual(len(units), 1)
        unit = units[0]
        self.assertEqual(unit.group, "g")
        start = engine.initial_state().image
        for step in unit.steps[:-1]:
            # every interior crash recovers to the group-start image
            self.assertEqual(step.recover_image.canonical(), start.canonical())
        self.assertEqual(unit.steps[-1].recover_image.canonical(), unit.steps[-1].image.canonical())

    def test_recovery_rolls_back_to_authorised_ancestor(self):
        doc = fx.base_board()
        doc["versions"][1]["claim"] = "c2"   # v1 authorised by a different claim
        board = fx.board_from_obj(doc)
        engine = Engine(board)
        state = engine.initial_state()
        steps = engine._publish(state, board.candidates["cand1"])
        image = steps[-1].image
        rec = engine.recover(image, frozenset())
        self.assertTrue(rec.ok)
        # a revoked claim on the committed version forces a re-enable
        revoked = image.with_revoked(["c2"])
        rec = engine.recover(revoked, frozenset())
        self.assertTrue(rec.ok)
        self.assertEqual(rec.rolled_back, "v0")
        self.assertEqual(rec.image.pointer, "v0")
        self.assertIn(("rollback:v1", "v0", "re-enabled"), rec.image.receipts)

    def test_recovery_fails_when_committed_is_not_served(self):
        state = self.engine.initial_state()
        steps = self.engine._publish(state, self.board.candidates["cand1"])
        image = steps[-1].image
        # knock two of the three copies of b-b out
        broken = image.without_data([("d1", "a"), ("d2", "a")])
        rec = self.engine.recover(broken, frozenset())
        self.assertFalse(rec.ok)
        self.assertEqual(rec.constraint, "isolation")

    def test_domain_down_blocks_writes(self):
        state = self.engine.initial_state()
        down = frozenset({"d1"})
        steps = self.engine._publish(
            type(state)(state.image, down, state.done), self.board.candidates["cand1"]
        )
        lost = [s for s in steps if "LOST" in s.detail]
        self.assertEqual(len(lost), 1)
        self.assertIn("d1", lost[0].detail)
        # only d2 receives b-b, so the candidate cannot be published
        self.assertEqual(steps[-1].phase, "held")

    def test_gc_keeps_retention_targets(self):
        state = self.engine.initial_state()
        image = self.engine._publish(state, self.board.candidates["cand1"])[-1].image
        keep = retention_targets(self.board, image)
        self.assertIn("v0", keep)
        self.assertIn("v1", keep)
        index = valid_index(image)
        for vid in keep:
            for entry in self.engine.geo[vid].manifest:
                self.assertIn(entry.block, index)

    def test_gc_releases_only_unprotected_blocks(self):
        state = self.engine.initial_state()
        image = self.engine._publish(state, self.board.candidates["cand1"])[-1].image
        steps = self.engine._gc(type(state)(image, frozenset(), ()))
        self.assertEqual(steps[0].phase, "noop")  # nothing unprotected


if __name__ == "__main__":
    unittest.main()
