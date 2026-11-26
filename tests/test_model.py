"""Board parsing and static validation."""

from __future__ import annotations

import unittest

import fixtures as fx
from branchpublish.errors import SpecError
from branchpublish.model import parse_board


class ParseTests(unittest.TestCase):
    def test_minimal_board_parses(self):
        board = fx.board_from_obj(fx.base_board())
        self.assertEqual(board.case_id, "test")
        self.assertEqual(board.domains, ("d1", "d2", "d3"))
        self.assertEqual(board.min_served, 2)
        self.assertEqual(len(board.candidates), 1)
        self.assertEqual(board.schedules[0].id, "s1")

    def test_default_schedule_is_registration_order(self):
        doc = fx.base_board()
        doc.pop("schedules")
        board = parse_board(doc)
        self.assertEqual(board.schedules[0].order, ("op1", "op2"))

    def test_single_domain_is_rejected(self):
        doc = fx.base_board(domains=["d1"])
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "domains")

    def test_min_served_below_two_is_rejected(self):
        doc = fx.base_board(min_served=1)
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "min-served")

    def test_min_served_above_domain_count_is_rejected(self):
        doc = fx.base_board(min_served=4)
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "min-served")

    def test_unknown_domain_in_block(self):
        doc = fx.base_board()
        doc["blocks"][0]["domains"] = ["dX"]
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "domain-unknown")

    def test_unknown_block_in_write(self):
        doc = fx.base_board()
        doc["candidates"][0]["writes"][0]["block"] = "b-missing"
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "block-unknown")

    def test_write_outside_registered_copy_domains(self):
        doc = fx.base_board()
        doc["blocks"][1]["domains"] = ["d1"]
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "copy-placement")

    def test_duplicate_cell_with_different_block(self):
        doc = fx.base_board()
        doc["candidates"][0]["writes"].append(
            {"domain": "d1", "replica": "a", "block": "b-a"}
        )
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "coordinate")

    def test_duplicate_digest_rejected(self):
        doc = fx.base_board()
        doc["blocks"][1]["digest"] = doc["blocks"][0]["digest"]
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "duplicate")

    def test_bad_digest_rejected(self):
        doc = fx.base_board()
        doc["blocks"][0]["digest"] = "sha256:xyz"
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "digest-format")

    def test_version_cycle_rejected(self):
        doc = fx.base_board()
        doc["versions"][0]["parent"] = "v1"
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "version-chain-cycle")

    def test_missing_parent_rejected(self):
        doc = fx.base_board()
        doc["versions"][1]["parent"] = "v-nope"
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "version-unknown")

    def test_ops_limited_to_eighteen(self):
        doc = fx.base_board()
        doc["ops"] = [{"id": f"op{i}", "kind": "gc"} for i in range(19)]
        doc["schedules"] = [{"id": "s1", "order": [f"op{i}" for i in range(19)]}]
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "limit")

    def test_groups_limited_to_eight(self):
        doc = fx.base_board()
        doc["ops"] = [{"id": f"op{i}", "kind": "gc"} for i in range(18)]
        doc["schedules"] = [{"id": "s1", "order": [f"op{i}" for i in range(18)]}]
        doc["groups"] = [
            {"id": f"g{i}", "ops": [f"op{2 * i}", f"op{2 * i + 1}"], "cost": 1}
            for i in range(9)
        ]
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "limit")

    def test_group_must_be_contiguous(self):
        doc = fx.base_board()
        doc["ops"] = [
            {"id": "a", "kind": "gc"},
            {"id": "b", "kind": "gc"},
            {"id": "c", "kind": "gc"},
        ]
        doc["schedules"] = [{"id": "s1", "order": ["a", "b", "c"]}]
        doc["groups"] = [{"id": "g", "ops": ["a", "c"], "cost": 1}]
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "group-contiguity")

    def test_schedule_must_be_permutation(self):
        doc = fx.base_board()
        doc["schedules"] = [{"id": "s1", "order": ["op1"]}]
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "schedule")

    def test_gc_scope_validated(self):
        doc = fx.base_board(gc_scope="everything")
        with self.assertRaises(SpecError) as ctx:
            parse_board(doc)
        self.assertEqual(ctx.exception.code, "gc-scope")

    def test_resolved_view_walks_parent_chain(self):
        board = fx.board_from_obj(fx.base_board())
        view = dict(board.resolved_view("v1"))
        self.assertEqual(view, {"core": "b-a", "rules": "b-b"})

    def test_initial_default_layout_gives_each_block_its_own_slot(self):
        board = fx.board_from_obj(fx.base_board())
        blocks = {b for _d, _r, b in board.initial_cells}
        self.assertEqual(blocks, {"b-a"})
        self.assertEqual(len({(d, r) for d, r, _b in board.initial_cells}), 3)


if __name__ == "__main__":
    unittest.main()
